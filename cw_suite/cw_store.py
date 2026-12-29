"""Storage: a Google Sheet of its own when the app is configured for one, otherwise local files.

Blank stays blank here (the MED registry stores blanks as 0). A reading of 0 and a reading that was never
taken mean different things.
"""
import os
import threading

import numpy as np
import pandas as pd

from cw_calc import DEFAULT_SETTINGS, READING_COLUMNS, READING_TEXT, REGISTER_COLUMNS, REGISTER_TEXT

TABLES = {
    "register": ("CW_Exchangers", REGISTER_COLUMNS, REGISTER_TEXT, ["Exchanger"]),
    "readings": ("CW_Readings", READING_COLUMNS, READING_TEXT, ["Exchanger", "Date"]),
    "settings": ("CW_Settings", ["Setting", "Value"], ["Setting"], ["Setting"]),
}
_LOCK = threading.Lock()        # all sessions share one process, so this covers read-merge-write


class StoreError(Exception):
    pass


def tidy(df, table):
    """Exact columns, numbers as numbers, text as text, no missing or repeated keys."""
    _, cols, text, keys = TABLES[table]
    df = df.copy()
    for c in cols:
        if c not in df:
            df[c] = "" if c in text else np.nan
        if c in text:
            df[c] = df[c].astype(object).where(df[c].notna(), "").astype(str).str.strip()
        else:
            df[c] = pd.to_numeric(df[c], errors="coerce").astype(float)
    df = df[cols]
    for k in keys:
        df = df[df[k] != ""]
    return df.drop_duplicates(keys, keep="last").reset_index(drop=True)


def merge(stored, new, table, clear_blanks=False, fill_only=False):
    """Put `new` into `stored` by key.

    default:       a filled cell replaces the stored one; a blank cell leaves it alone (uploads)
    clear_blanks:  the row is taken as it is, blanks included (editing on screen)
    fill_only:     only cells that are blank in the store are filled
    """
    keys = TABLES[table][3]
    a, b = tidy(stored, table).set_index(keys), tidy(new, table).set_index(keys)
    a, b = a.replace("", np.nan).astype(object), b.replace("", np.nan).astype(object)
    common = b.index.intersection(a.index)
    if clear_blanks:
        a.loc[common] = b.loc[common]
    elif len(common):
        x, y = a.loc[common], b.loc[common]
        a.loc[common] = x.where(x.notna(), y) if fill_only else y.where(y.notna(), x)
    out = pd.concat([a, b.loc[b.index.difference(a.index)]])
    return tidy(out.reset_index(), table).sort_values(keys).reset_index(drop=True)


class LocalStore:
    kind = "local"

    def __init__(self, folder):
        self.folder = folder

    def _path(self, table):
        return os.path.join(self.folder, TABLES[table][0] + ".csv")

    def _read(self, table):
        p = self._path(table)
        return pd.read_csv(p, dtype=object, keep_default_na=False) if os.path.exists(p) else pd.DataFrame()

    def _write(self, table, df, old_rows):
        os.makedirs(self.folder, exist_ok=True)
        tmp = self._path(table) + ".tmp"
        df.to_csv(tmp, index=False)
        os.replace(tmp, self._path(table))

    def load(self, table):
        try:
            return tidy(self._read(table), table)
        except Exception as e:
            raise StoreError(str(e)) from e

    def save(self, table, new, delete=None, **how):
        """Re-read, merge, write. The stored table is left as it was if any step fails."""
        try:
            with _LOCK:
                stored = tidy(self._read(table), table)
                out = merge(stored, new, table, **how)
                if delete:
                    out = out[~out["Exchanger"].isin(delete)].reset_index(drop=True)
                self._write(table, out, len(stored))
            return out
        except Exception as e:
            raise StoreError(str(e)) from e


class SheetStore(LocalStore):
    kind = "cloud"

    def __init__(self, book):
        self.book = book

    def _tab(self, table, create=False):
        import gspread
        title, cols = TABLES[table][0], TABLES[table][1]
        try:
            return self.book.worksheet(title)
        except gspread.exceptions.WorksheetNotFound:
            return self.book.add_worksheet(title=title, rows=1000, cols=len(cols)) if create else None

    def _read(self, table):
        ws = self._tab(table)
        rows = ws.get_all_values(value_render_option="UNFORMATTED_VALUE") if ws else []
        return pd.DataFrame(rows[1:], columns=rows[0]) if len(rows) > 1 else pd.DataFrame()

    def _write(self, table, df, old_rows):
        ws = self._tab(table, create=True)
        rows = [list(df.columns)] + [["" if v != v else v for v in r] for r in df.astype(object).values.tolist()]
        blank = [[""] * len(df.columns)] * max(0, old_rows + 1 - len(rows))
        need = len(rows) + len(blank)
        if need > ws.row_count or len(df.columns) > ws.col_count:
            ws.resize(rows=max(ws.row_count, need + 1000), cols=max(ws.col_count, len(df.columns)))
        ws.update(rows + blank, "A1", raw=True)         # one request: it either all goes through or none does


def open_store(secrets, local_folder):
    """The Google Sheet if this deployment is set up for one. Never falls back to local files silently."""
    if "gcp_service_account" not in secrets:
        return LocalStore(local_folder)
    try:
        import gspread
        info = dict(secrets["gcp_service_account"])
        info["private_key"] = info["private_key"].replace("\\n", "\n")
        client = gspread.service_account_from_dict(info)
        return SheetStore(client.open(secrets.get("cw_sheet_name", "CW_Suite_Database")))
    except Exception as e:
        raise StoreError(f"{type(e).__name__}: {e}") from e


def settings_from(df):
    out = dict(DEFAULT_SETTINGS)
    for k, v in zip(df["Setting"], df["Value"]):
        if k in out and v == v:
            out[k] = float(v)
    return out
