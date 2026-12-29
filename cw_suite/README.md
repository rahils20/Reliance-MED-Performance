# Cooling Water Management Suite

Tracks cooling water flow and heat transfer of the exchangers served by each cooling tower. It is a separate
app from the MED/RO suite: its own page, its own database, no shared code.

**No site data belongs in this repository.** Exchangers, tags and readings come from the workbooks uploaded in the app.

## Run it on a computer

    pip install -r cw_suite/requirements.txt
    streamlit run cw_suite/app.py

Data is then kept in `cw_suite/data/` on that computer (ignored by git).

## Put it online (Streamlit Cloud)

1. Create a new, empty Google Sheet named `CW_Suite_Database` and share it (Editor) with the service account's email.
2. On share.streamlit.io create a new app from this repository with main file `cw_suite/app.py`.
3. In the app's Secrets add the same `[gcp_service_account]` block the MED app uses and, **above it**:

       cw_password = "choose a strong password"
       cw_sheet_name = "CW_Suite_Database"

   The app will not open without a password once it is connected to a sheet.
4. Open **Upload**: first the survey workbooks, then the critical exchanger list.

## What it works out

- **Ideal flow** for the heat each exchanger is removing now, and which exchangers could release water.
- **Findings** per exchanger: supply problem or choking, falling flow, heat transfer loss, hot return, low velocity.
- **HTC (U)** where all four temperatures and the area are known. Tube OD, ID, length and passes are enough for the area.
- **What if**: process outlet and CW return at another flow, supply temperature or cleanliness.

The formulas and limits are listed on the Settings page.

## Collecting readings

- **Field Round**: one exchanger at a time on a phone, checked before saving. `?ex=TAG` in the address opens that exchanger, and
  the page prints QR labels that do this. It needs a phone signal and, when online, the app password.
- **Enter Survey**: a whole unit as a table.
- **Upload**: the survey workbooks.

## Files

| File | Purpose |
|---|---|
| `app.py` | Screens |
| `cw_import.py` | Reads the survey workbooks and the critical list |
| `cw_calc.py` | All calculations and the status rules |
| `cw_store.py` | Google Sheet or local file storage |
| `cw_report.py` | Word report and QR labels |
| `tests/` | `python -m pytest cw_suite/tests` (made-up exchangers only) |
