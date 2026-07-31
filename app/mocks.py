"""Mocked external systems.

The real world here is phones, PCP front desks, and Medicare portals -- there
is *no* clean API. So we simulate each external party with deterministic,
seedable behavior that reproduces the documented failure modes:

  * suppliers: no-answer, not accepting, out of stock, out of area, or
    "yes then silent", or genuinely available.
  * PCP office: order can be lost, worked slowly (needs nudging), signed with
    the wrong billing code, or signed correctly.
  * Medicare: eligibility + coverage rules for K0001, incl. prior-auth.
  * patient: usually reachable, occasionally goes quiet.

All behavior is driven by a per-case Random seeded from the case id, so a demo
run is reproducible. Nothing here talks to a real network.
"""
from __future__ import annotations

import random
from dataclasses import dataclass

from .models import SupplierOutcome


# --------------------------------------------------------------------------- #
# Supplier phone system
# --------------------------------------------------------------------------- #
@dataclass
class SupplierCallResult:
    outcome: SupplierOutcome
    eta_days: int | None = None
    note: str = ""


class SupplierPhoneMock:
    """Simulates calling a DME supplier's phone line.

    Each supplier is assigned a stable hidden "profile" (derived from the seed)
    so repeated calls to the same supplier behave consistently -- e.g. a
    no-answer supplier eventually picks up, a "silent after yes" supplier
    agrees on the first call then never delivers.
    """

    def __init__(self, seed: int):
        self._rng = random.Random(seed)
        self._profiles: dict[str, str] = {}

    def _profile_for(self, supplier_name: str) -> str:
        if supplier_name not in self._profiles:
            # Weighted so ~1/3 are genuinely usable, matching the "work the list"
            # reality where most suppliers can't actually serve the patient.
            self._profiles[supplier_name] = self._rng.choices(
                population=[
                    "available",
                    "silent_after_yes",
                    "not_accepting",
                    "out_of_stock",
                    "out_of_area",
                    "flaky",  # tends to not answer the first time
                ],
                weights=[28, 12, 20, 18, 10, 12],
                k=1,
            )[0]
        return self._profiles[supplier_name]

    def call(self, supplier_name: str, attempt: int) -> SupplierCallResult:
        profile = self._profile_for(supplier_name)

        if profile == "flaky" and attempt < 2:
            return SupplierCallResult(SupplierOutcome.NO_ANSWER, note="No answer, will retry")

        if profile == "not_accepting":
            return SupplierCallResult(
                SupplierOutcome.NOT_ACCEPTING, note="Not taking new Medicare patients"
            )
        if profile == "out_of_stock":
            return SupplierCallResult(
                SupplierOutcome.OUT_OF_STOCK, note="No K0001 in stock"
            )
        if profile == "out_of_area":
            return SupplierCallResult(
                SupplierOutcome.OUT_OF_AREA, note="Does not serve patient's area"
            )
        if profile == "silent_after_yes":
            # Agrees up front; the ghosting is detected later by the coordinator
            # when no delivery confirmation arrives.
            return SupplierCallResult(
                SupplierOutcome.SILENT_AFTER_YES,
                eta_days=self._rng.randint(3, 6),
                note="Agreed to deliver (will later go silent)",
            )

        # available (or flaky that finally answered)
        return SupplierCallResult(
            SupplierOutcome.AVAILABLE,
            eta_days=self._rng.randint(2, 5),
            note="Accepting Medicare, K0001 in stock",
        )

    def confirm_delivery(self, supplier_name: str) -> bool:
        """After a supplier says yes, did they actually follow through?

        'silent_after_yes' suppliers never confirm; everyone else does.
        """
        return self._profile_for(supplier_name) != "silent_after_yes"


# --------------------------------------------------------------------------- #
# PCP office
# --------------------------------------------------------------------------- #
@dataclass
class PCPResult:
    status: str  # lost | in_progress | signed | wrong_code
    ordered_code: str | None = None
    note: str = ""


class PCPOfficeMock:
    """Simulates a PCP front desk / portal working a written order.

    The order request can be lost, worked slowly (needs a nudge or two before
    it's signed), signed with the wrong billing code, or signed correctly.
    """

    def __init__(self, seed: int, correct_code: str):
        self._rng = random.Random(seed ^ 0x5EED)
        self._correct_code = correct_code
        # Decide the office's behavior for this case once.
        self._behavior = self._rng.choices(
            population=["lost_then_found", "slow", "wrong_code", "prompt"],
            weights=[15, 40, 15, 30],
            k=1,
        )[0]
        # How many nudges before the order is signed (for slow/lost behaviors).
        self._nudges_needed = self._rng.randint(1, 2)

    def request_order(self) -> PCPResult:
        if self._behavior == "lost_then_found":
            return PCPResult("lost", note="Office has no record of the request")
        if self._behavior == "prompt":
            return PCPResult(
                "signed", ordered_code=self._correct_code, note="Order signed"
            )
        # slow / wrong_code -> acknowledged, being worked
        return PCPResult("in_progress", note="Request received, in the queue")

    def nudge(self, nudge_count: int) -> PCPResult:
        """A follow-up. Returns the current state after the nudge."""
        if self._behavior == "lost_then_found":
            # After the first nudge we resend; then it behaves like 'slow'.
            if nudge_count < self._nudges_needed:
                return PCPResult("in_progress", note="Resent; now in the queue")
            return self._sign()
        if self._behavior in ("slow", "wrong_code"):
            if nudge_count < self._nudges_needed:
                return PCPResult("in_progress", note="Still being worked")
            return self._sign()
        # prompt offices are already signed
        return self._sign()

    def _sign(self) -> PCPResult:
        if self._behavior == "wrong_code":
            wrong = "K0004" if self._correct_code != "K0004" else "K0001"
            return PCPResult(
                "wrong_code", ordered_code=wrong, note=f"Signed with wrong code {wrong}"
            )
        return PCPResult("signed", ordered_code=self._correct_code, note="Order signed")

    def correct_code(self) -> PCPResult:
        """Ask the office to re-issue with the correct billing code."""
        return PCPResult(
            "signed", ordered_code=self._correct_code, note="Re-issued with correct code"
        )


# --------------------------------------------------------------------------- #
# Medicare / insurance
# --------------------------------------------------------------------------- #
@dataclass
class CoverageResult:
    eligible: bool
    prior_auth_required: bool
    patient_responsibility_pct: int
    coverage_doc_url: str
    note: str = ""


class MedicareMock:
    """Simulates a Medicare eligibility + coverage lookup for a billing code.

    Coverage rules are keyed by billing code. For a standard manual wheelchair
    (K0001) under Part B: eligible, no prior auth, patient owes ~20%.
    """

    COVERAGE = {
        "K0001": CoverageResult(
            eligible=True,
            prior_auth_required=False,
            patient_responsibility_pct=20,
            coverage_doc_url="https://www.medicare.gov/coverage/wheelchairs-scooters",
            note="Standard manual wheelchair covered under Part B",
        ),
        # A power wheelchair, by contrast, typically needs prior authorization.
        "K0004": CoverageResult(
            eligible=True,
            prior_auth_required=True,
            patient_responsibility_pct=20,
            coverage_doc_url="https://www.medicare.gov/coverage/wheelchairs-scooters",
            note="Higher-tier chair: prior authorization required",
        ),
    }

    def check_coverage(self, billing_code: str, has_part_b: bool) -> CoverageResult:
        if not has_part_b:
            return CoverageResult(
                eligible=False,
                prior_auth_required=False,
                patient_responsibility_pct=100,
                coverage_doc_url="https://www.medicare.gov/coverage/wheelchairs-scooters",
                note="No Part B: DME not covered",
            )
        return self.COVERAGE.get(
            billing_code,
            CoverageResult(
                eligible=False,
                prior_auth_required=False,
                patient_responsibility_pct=100,
                coverage_doc_url="https://www.medicare.gov/coverage/wheelchairs-scooters",
                note=f"No coverage rule found for {billing_code}",
            ),
        )

    def submit_prior_auth(self, billing_code: str) -> bool:
        # Deterministic approve for the demo; a real system would poll a portal.
        return True


# --------------------------------------------------------------------------- #
# Patient contact
# --------------------------------------------------------------------------- #
class PatientContactMock:
    """Simulates reaching the patient for status updates."""

    def __init__(self, seed: int, reachable: bool):
        self._rng = random.Random(seed ^ 0xCAFE)
        self._reachable = reachable

    def send_update(self, message: str) -> bool:
        if not self._reachable:
            return False
        # Occasionally a call is missed but generally reachable.
        return self._rng.random() > 0.1
