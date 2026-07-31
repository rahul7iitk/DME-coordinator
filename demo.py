"""Standalone demo driver -- runs the coordination engine without the server.

Usage:
    python demo.py            # run Eleanor's case with the default seed
    python demo.py --seed 7   # force a different scenario (different failures)

It creates Eleanor's case, drives it to completion, and prints the full
timeline of what the "software care advocate" did, followed by a summary.
"""
from __future__ import annotations

import argparse

from app.coordinator import Coordinator
from app.models import CaseState
from app.seed import make_eleanor_case


SURFACE_ICON = {
    "case": "🧭",
    "supplier": "📦",
    "pcp": "🩺",
    "insurance": "💳",
    "patient": "📞",
}


def main() -> None:
    parser = argparse.ArgumentParser(description="DME coordination demo")
    parser.add_argument("--seed", type=int, default=None, help="override case id for a different scenario")
    parser.add_argument("--max-ticks", type=int, default=30)
    args = parser.parse_args()

    case = make_eleanor_case()
    if args.seed is not None:
        case.id = f"case_seed{args.seed}"

    coord = Coordinator(case)

    print("=" * 78)
    print("DME BACK-END COORDINATION — DEMO")
    print("=" * 78)
    print(f"Patient   : {case.patient.name}, {case.patient.age}")
    print(f"Plan      : {case.patient.medicare_plan} (supplemental: {case.patient.has_supplemental})")
    print(f"Equipment : {case.equipment.description} [{case.equipment.billing_code}]")
    print(f"PCP       : {case.pcp.name}, {case.pcp.practice}")
    print(f"Suppliers : {len(case.supplier_research.contacts)} in directory")
    print(f"Case id   : {case.id}")
    print("-" * 78)

    coord.run_to_completion(max_ticks=args.max_ticks)

    print("TIMELINE")
    print("-" * 78)
    for e in case.events:
        icon = SURFACE_ICON.get(e.surface, "•")
        print(f"{icon} [{e.surface:<9}] {e.message}")

    print("-" * 78)
    print("OUTCOME")
    print("-" * 78)
    print(f"Final state : {case.state.value}")
    ms = case.matched_supplier
    print(f"Supplier    : {ms.supplier.supplier_name if ms else '— none —'}"
          + (f" (ETA ~{ms.eta_days}d)" if ms and ms.eta_days else ""))
    print(f"Order code  : {case.pcp_order.ordered_code} (needed {case.equipment.billing_code})")
    print(f"Coverage    : {case.insurance.eligibility.value}, "
          f"patient owes ~{case.insurance.patient_responsibility_pct}%")
    print(f"Patient upds: {case.patient_callback.updates_sent} sent")
    print(f"Total events: {len(case.events)}")

    if case.state == CaseState.DELIVERY_SCHEDULED:
        print("\n✅ Case coordinated end-to-end: order signed, coverage confirmed, supplier matched.")
    elif case.state == CaseState.BLOCKED:
        print("\n⛔ Case blocked — needs a human care advocate to intervene.")
    else:
        print(f"\n⚠️  Case ended in state: {case.state.value}")


if __name__ == "__main__":
    main()
