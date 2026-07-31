"""Seed data: Eleanor Martinez's case and the sample supplier directory.

Data is taken verbatim from the problem statement. The supplier directory is
intentionally sparse (name/phone/address only) -- no stock or in-network flags
-- to match the real shape of what a care advocate actually has.
"""
from __future__ import annotations

from .models import (
    Case,
    Equipment,
    PCP,
    Patient,
    Supplier,
    SupplierContact,
    SupplierResearch,
)

# name, phone, address  (from the sample supplier directory)
SUPPLIER_DIRECTORY: list[Supplier] = [
    Supplier(supplier_name="Lakeshore Home Medical Equipment", phone="(312) 555-0142", address="1820 N Clark St, Chicago, IL 60614"),
    Supplier(supplier_name="Windy City Mobility & DME", phone="(312) 555-0177", address="435 W Erie St, Chicago, IL 60654"),
    Supplier(supplier_name="Prairie State Medical Supply", phone="(773) 555-0211", address="3344 N Western Ave, Chicago, IL 60618"),
    Supplier(supplier_name="Northside CarePlus Equipment", phone="(773) 555-0288", address="5215 N Clark St, Chicago, IL 60640"),
    Supplier(supplier_name="ChicagoLand Durable Medical", phone="(312) 555-0301", address="900 S Wabash Ave, Chicago, IL 60605"),
    Supplier(supplier_name="Roosevelt Medical Supply Co", phone="(312) 555-0319", address="1147 W Roosevelt Rd, Chicago, IL 60608"),
    Supplier(supplier_name="Halsted Home Health Supply", phone="(773) 555-0356", address="2870 N Halsted St, Chicago, IL 60657"),
    Supplier(supplier_name="Midwest Mobility Solutions", phone="(847) 555-0402", address="6601 W Touhy Ave, Niles, IL 60714"),
    Supplier(supplier_name="Belmont Medical Equipment", phone="(773) 555-0447", address="3400 W Belmont Ave, Chicago, IL 60618"),
    Supplier(supplier_name="Lincoln Park DME Services", phone="(312) 555-0468", address="2401 N Lincoln Ave, Chicago, IL 60614"),
    Supplier(supplier_name="South Loop Medical Supply", phone="(312) 555-0490", address="1530 S State St, Chicago, IL 60605"),
    Supplier(supplier_name="Evanston Home Medical", phone="(847) 555-0533", address="1700 Central St, Evanston, IL 60201"),
]


def make_eleanor_case() -> Case:
    """Build the starting case exactly as intake handed it over."""
    return Case(
        patient=Patient(
            name="Eleanor Martinez",
            age=72,
            medicare_plan="Original Medicare (Part B)",
            has_supplemental=False,
            phone="(312) 555-0110",
            reachable=True,
        ),
        equipment=Equipment(description="Standard manual wheelchair", billing_code="K0001"),
        pcp=PCP(
            name="Dr. Sarah Chen",
            practice="Sunrise Family Medicine",
            phone="(312) 555-0198",
            location="Chicago, IL",
        ),
        supplier_research=SupplierResearch(
            contacts=[SupplierContact(supplier=s) for s in SUPPLIER_DIRECTORY]
        ),
    )
