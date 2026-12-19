"""
Builds a hands-on scenario for Hermes AI: one new customer, "Lakeside Foods", with
3 months of purchase-order exports and 12 vendor invoices (some with planted mistakes).

Run from the repo root (it reuses the benchmark's PDF layouts in generate_chaos.py):
    python -m backend.scripts.test_data.make_files
"""
import csv
import io
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO))
from backend.scripts.generate_chaos import LAYOUTS, _indian, _inv, _line, _scan  # noqa: E402

OUT = Path(__file__).resolve().parent
ERP = OUT / "1_purchase_orders"
INV = OUT / "2_invoices"

TITLE_ROWS = ["LAKESIDE FOODS PVT LTD - PURCHASE REGISTER", "Exported 31/12/2026 14:05 from FoodERP v7"]
BASE_HEADERS = ["Order Ref", "Supplier Name", "Material Code", "Material Text", "Order Qty", "UoM"]

# (po, vendor, sku, description, qty, uom, unit price, delivery date as dd/mm/yyyy or ISO)
JAN = [
    ("LF-5001", "Nashik Agro Produce", "RM-ONION-01", "Red Onion Grade A", 2000, "KG", "32.50", "08/01/2027"),
    ("LF-5002", "Konkan Spices Co", "SP-CHILLI-02", "Kashmiri Chilli Powder", 150, "KG", "640.00", "12/01/2027"),
    ("LF-5003", "Shree Packaging Industries", "PK-POUCH-500", "Laminated Pouch 500g", 20000, "EA", "2.75", "15/01/2027"),
    ("LF-5004", "Malwa Oils & Fats", "OIL-SUN-15", "Refined Sunflower Oil 15L Tin", 80, "EA", "2150.00", "18/01/2027"),
    ("LF-5004", "Malwa Oils & Fats", "OIL-GN-15", "Groundnut Oil 15L Tin", 40, "EA", "2900.00", "18/01/2027"),
    ("LF-5005", "Cauvery Cold Chain", "SV-REEFER-01", "Reefer Truck Hire (per trip)", 12, "EA", "18500.00", "20/01/2027"),
    ("LF-5006", "Konkan Spices Co", "SP-TURM-03", "Turmeric Powder", 200, "KG", "410.00", "22/01/2027"),
    ("LF-5007", "Shree Packaging Industries", "PK-CARTON-12", "Shipper Carton 12-pack", 3000, "EA", "38.00", "25/01/2027"),
]
FEB = [
    ("LF-5008", "Nashik Agro Produce", "RM-TOMATO-01", "Tomato Hybrid", 1500, "KG", "28.00", "05/02/2027"),
    ("LF-5009", "Malwa Oils & Fats", "OIL-SUN-15", "Refined Sunflower Oil 15L Tin", 60, "EA", "2180.00", "14/02/2027"),
    ("LF-5010", "Deccan Dairy Cooperative", "DY-GHEE-01", "Cow Ghee 1L", 500, "EA", "610.00", "20/02/2027"),
]
MAR = [
    ("LF-5011", "Konkan Spices Co", "SP-CUMIN-04", "Cumin Seeds", 120, "KG", "520.00", "2027-03-06"),
    ("LF-5012", "Shree Packaging Industries", "PK-POUCH-1K", "Laminated Pouch 1kg", 10000, "EA", "3.40", "2027-03-12"),
    ("LF-5013", "Cauvery Cold Chain", "SV-REEFER-01", "Reefer Truck Hire (per trip)", 8, "EA", "18500.00", "2027-03-18"),
]


def write_csv(name: str, rows: list[tuple], price_header: str, price_fmt) -> None:
    buf = io.StringIO()
    for t in TITLE_ROWS:
        buf.write(t + "\n")
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(BASE_HEADERS + [price_header, "Curr.", "Need By"])
    for po, vendor, sku, desc, qty, uom, price, date in rows:
        w.writerow([po, vendor, sku, desc, qty, uom, price_fmt(price), "INR", date])
    (ERP / name).write_text(buf.getvalue(), encoding="utf-8")


def invoices() -> list[dict]:
    S, K, M, C = "Shree Packaging Industries", "Konkan Spices Co", "Malwa Oils & Fats", "Cauvery Cold Chain"
    return [
        _inv("01_clean_onions_first_truck.pdf", "keyvalue", "Nashik Agro Produce", "NAP/2701", "2027-01-09", "LF-5001",
             [_line("RM-ONION-01", "Red Onion Grade A", 800, "32.50")],
             note="First truckload, 800 of 2000 kg. Clean."),
        _inv("02_clean_pouches_part1.pdf", "table", S, "SPI-1188", "2027-01-16", "LF-5003",
             [_line("PK-POUCH-500", "Laminated Pouch 500g", 12000, "2.75")],
             note="Split shipment 1 of 2 (12,000 of 20,000). PO becomes PARTIALLY_FULFILLED."),
        _inv("03_clean_pouches_part2.pdf", "block", S, "SPI-1203", "2027-01-20", "LF-5003",
             [_line("PK-POUCH-500", "Laminated Pouch 500g", 8000, "2.75")],
             note="Split shipment 2 of 2 (the remaining 8,000). PO becomes CLOSED."),
        _inv("04_scanned_oils.pdf", "keyvalue", M, "MOF-0091", "2027-01-19", "LF-5004",
             [_line("OIL-SUN-15", "Refined Sunflower Oil 15L Tin", 80, "2150.00"),
              _line("OIL-GN-15", "Groundnut Oil 15L Tin", 40, "2900.00")],
             scanned=True, note="A scan with no selectable text, so it goes to the vision model. Clean."),
        _inv("05_small_price_rise_ok.pdf", "table", K, "KSC-2207", "2027-01-13", "LF-5002",
             [_line("SP-CHILLI-02", "Kashmiri Chilli Powder", 150, "650.00")],
             note="Price 650 vs PO 640: +1.56%, inside the 2% tolerance. Clean."),
        _inv("06_price_hike_reefer.pdf", "block", C, "CCC-0077", "2027-01-21", "LF-5005",
             [_line("SV-REEFER-01", "Reefer Truck Hire (per trip)", 12, "19800.00")],
             expected_codes=["PRICE_VARIANCE"], note="19,800 vs PO 18,500: +7.03%."),
        _inv("07_overbill_pouches.pdf", "keyvalue", S, "SPI-1240", "2027-01-27", "LF-5003",
             [_line("PK-POUCH-500", "Laminated Pouch 500g", 1500, "2.75")],
             expected_codes=["PO_CLOSED", "QTY_OVERBILL"],
             note="1,500 more pouches on a PO that 02 + 03 already billed in full. Upload after 02 and 03."),
        _inv("08_math_error_turmeric.pdf", "table", K, "KSC-2231", "2027-01-23", "LF-5006",
             [_line("SP-TURM-03", "Turmeric Powder", 200, "410.00")],
             total="97760.00", expected_codes=["MATH_MISMATCH"],
             note="Grand total is 1,000 more than subtotal + GST (96,760)."),
        _inv("09_unknown_item_cartons.pdf", "keyvalue", S, "SPI-1255", "2027-01-26", "LF-5007",
             [_line("PK-CARTON-12", "Shipper Carton 12-pack", 1000, "38.00"),
              _line("PK-CARTON-24", "Shipper Carton 24-pack", 200, "55.00")],
             expected_codes=["UNKNOWN_SKU"], note="The 24-pack carton was never ordered on LF-5007."),
        _inv("10_wrong_vendor_turmeric.pdf", "block", "Ratnagiri Traders", "RT-118", "2027-01-24", "LF-5006",
             [_line("SP-TURM-03", "Turmeric Powder", 100, "410.00")],
             expected_codes=["VENDOR_MISMATCH"], note="LF-5006 was placed with Konkan Spices, not Ratnagiri Traders."),
        _inv("11_duplicate_of_01.pdf", "table", "Nashik Agro Produce", "NAP/2701", "2027-01-09", "LF-5001",
             [_line("RM-ONION-01", "Red Onion Grade A", 800, "32.50")],
             expected_codes=["DUPLICATE_INVOICE"],
             note="Same invoice number as 01 in a different layout, so a different file: caught by vendor + number."),
        _inv("12_ghee_needs_feb_file.pdf", "keyvalue", "Deccan Dairy Cooperative", "DDC-4410", "2027-02-21", "LF-5010",
             [_line("DY-GHEE-01", "Cow Ghee 1L", 500, "610.00")],
             note="LF-5010 is only in the February export. Clean once February is approved; PO_NOT_FOUND before."),
    ]


def main() -> None:
    ERP.mkdir(parents=True, exist_ok=True)
    INV.mkdir(parents=True, exist_ok=True)

    write_csv("1_jan_first_export.csv", JAN, "Price/Unit", lambda p: f"₹ {_indian(p)}")
    write_csv("2_feb_column_renamed.csv", FEB, "Rate (INR)", _indian)
    write_csv("3_mar_dates_changed.csv", MAR, "Rate (INR)", _indian)

    expected = []
    for spec in invoices():
        pdf = LAYOUTS[spec["layout"]](spec)
        if spec["scanned"]:
            pdf = _scan(pdf)
        (INV / spec["filename"]).write_bytes(pdf)
        expected.append({
            "file": spec["filename"],
            "expected_status": "NEEDS_REVIEW" if spec["expected_codes"] else "AUTO_APPROVED",
            "expected_codes": spec["expected_codes"],
            "note": spec["note"],
        })
    (OUT / "expected_results.json").write_text(json.dumps(expected, indent=2), encoding="utf-8")
    print(f"Wrote 3 ERP files to {ERP} and {len(expected)} invoices to {INV}")


if __name__ == "__main__":
    main()
