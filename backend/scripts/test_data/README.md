# Hermes tryout: Lakeside Foods

A practice customer, **Lakeside Foods Pvt Ltd**, a food maker that buys onions, spices,
packaging, oil and truck hire. You'll onboard its purchase orders, then check
12 vendor invoices against them.

Open the console at http://localhost:5173 (the API and worker must be running too).

**Order matters.** Invoices are checked against POs that are already loaded, and some
invoices depend on earlier ones. Follow the steps in order.

---

## Step 0: Create the client

Create a new client (name `Lakeside Foods`, code `LAKESIDE`) and select it.

## Step 1: The first PO export (January)

**ERP onboarding** tab → upload `1_purchase_orders/1_jan_first_export.csv`.

Look at the file first: two title lines above the real header, prices like `₹ 1,45,000.00`,
dates like `15/01/2027`.

**Expect:** `PENDING_MAPPING`. Mapping Studio opens with the AI's draft. Check that it found
the real header row, strips the `₹` and commas, and parses dates as `%d/%m/%Y`.
Try changing a transform and watch the preview update. Then approve: **8 rows loaded.**

**Bonus:** upload the same January file again *now*. It should finish as `COMPLETED` in
milliseconds with no AI call, because the headers match a saved mapping. Do this before
Step 4, which retires the January format.

## Step 2: Invoices 01–11

**Invoices** tab → upload these **one at a time, in order**, letting each one finish:

| File | Expect | Why |
|---|---|---|
| `01_clean_onions_first_truck.pdf` | ✅ AUTO_APPROVED | 800 of 2,000 kg onions |
| `02_clean_pouches_part1.pdf` | ✅ AUTO_APPROVED | Split shipment 1/2: 12,000 of 20,000 pouches |
| `03_clean_pouches_part2.pdf` | ✅ AUTO_APPROVED | Split shipment 2/2: the other 8,000. The PO is now CLOSED. |
| `04_scanned_oils.pdf` | ✅ AUTO_APPROVED | A scan (no selectable text): mode = VISION, slower |
| `05_small_price_rise_ok.pdf` | ✅ AUTO_APPROVED | 650 vs 640 (+1.56%), inside the 2% tolerance |
| `06_price_hike_reefer.pdf` | ⚠️ `PRICE_VARIANCE` | 19,800 vs 18,500 (+7%) |
| `07_overbill_pouches.pdf` | ⚠️ `PO_CLOSED`, `QTY_OVERBILL` | 1,500 more pouches on the PO that 02 + 03 already billed in full |
| `08_math_error_turmeric.pdf` | ⚠️ `MATH_MISMATCH` | Grand total is 1,000 too high |
| `09_unknown_item_cartons.pdf` | ⚠️ `UNKNOWN_SKU` | Bills a 24-pack carton that was never ordered |
| `10_wrong_vendor_turmeric.pdf` | ⚠️ `VENDOR_MISMATCH` | Ratnagiri Traders billing Konkan Spices' PO |
| `11_duplicate_of_01.pdf` | ⚠️ `DUPLICATE_INVOICE` | Same vendor + invoice number as 01, in a different layout |

Open a ⚠️ invoice: you'll see the PDF next to the extracted fields and an explanation of each problem.

**Try reviewing:** open `08_math_error_turmeric.pdf`, fix the total to `96760.00`, tick the box
that says the PDF itself was wrong (the vendor's arithmetic, not a misread), and approve.
Then check the metrics bar. Document errors don't count against extraction accuracy.

## Step 3: An invoice that's too early (optional)

Upload `12_ghee_needs_feb_file.pdf` **now** if you want to see what happens when the PO
isn't loaded yet: ⚠️ `PO_NOT_FOUND`.

If you do this, re-uploading the same file later returns the stored result instead of
re-checking it (exact duplicates are recognised by file contents). To see it pass, skip
this step and upload it after Step 4.

## Step 4: February: a column was renamed

**ERP onboarding** → upload `1_purchase_orders/2_feb_column_renamed.csv`.

The customer's IT team renamed `Price/Unit` to `Rate (INR)`.

**Expect:** `DRIFT_QUARANTINED`, **structural** drift. Nothing is loaded. The drift view shows
`Price/Unit` missing and `Rate (INR)` new, and the AI's patch maps `unit_price` to the new
column. Approve: **3 rows loaded.**

Now upload `12_ghee_needs_feb_file.pdf` (if you skipped Step 3): ✅ AUTO_APPROVED, since
its PO, LF-5010, only exists in the February file.

## Step 5: March: dates changed format silently

Upload `1_purchase_orders/3_mar_dates_changed.csv`.

The headers are identical to February, but dates switched from `20/02/2027` to `2027-03-06`.

**Expect:** `DRIFT_QUARANTINED`, **semantic** drift. Every delivery date failed to parse
with the saved mapping, so the batch was held instead of loading empty dates. The patch
changes the date format to `%Y-%m-%d`. Approve: **3 rows**, saved as **version 2** of the
February mapping.

---

## Starting over

Exact-duplicate PDFs are recognised **across all clients**. To replay the scenario, delete
the Lakeside Foods client first (`DELETE /clients/{id}` at http://127.0.0.1:8000/docs).
That removes its invoices, and the same PDFs can be uploaded again.

## Files here

- `1_purchase_orders/`: the three monthly PO exports
- `2_invoices/`: the 12 invoice PDFs
- `expected_results.json`: the expected status and codes for each invoice
- `make_files.py`: regenerates everything. From the repo root: `python -m backend.scripts.test_data.make_files`
