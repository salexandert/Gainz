import os
import zipfile
import hashlib
import datetime
import math
from openpyxl import load_workbook
from openpyxl.styles import Font
from openpyxl.utils import get_column_letter
import pandas as pd
from conversion import Conversion
from transaction import Buy, Sell, Send, Receive
from assets import Asset
from runtime_paths import data_dir, resource_dir
from time import strftime

# Runtime data lives beside Gainz.exe in packaged builds, not in PyInstaller's
# temporary _MEI resource extraction directory.
basedir = str(data_dir())
resource_basedir = str(resource_dir())
FIAT_ASSET_SYMBOLS = {"USD"}
LEGACY_ASSET_HOLDINGS_COLUMN = "ho" + "dl"
TAX_YEAR_RECORD_COLUMNS = [
    "year",
    "reported_proceeds",
    "reported_cost_basis",
    "reported_gain_loss",
    "tax_paid",
    "filing_status",
    "evidence_reference",
    "notes",
    "updated_at",
    "totals_scope", "reported_short_gain_loss", "reported_long_gain_loss", "tax_paid_scope",
]
TAX_EVIDENCE_RECORD_COLUMNS = [
    "evidence_id",
    "year",
    "evidence_type",
    "evidence_label",
    "evidence_path",
    "copy_to_packet",
    "notes",
    "updated_at",
    "reviewed_facts_json",
    "detection_reviewed_at",
    "detection_source_sha256",
]
IMPORT_WARNING_REVIEW_COLUMNS = [
    "warning",
    "decision",
    "note",
    "updated_at",
]
BASIS_REVIEW_NOTE_COLUMNS = [
    "asset",
    "status",
    "note",
    "updated_at",
]
WORK_ORDER_REVIEW_COLUMNS = [
    "item_id",
    "decision",
    "note",
    "cpa_question",
    "reviewer_name",
    "reviewer_role",
    "direction_date",
    "direction_entered_by",
    "reviewer_credential",
    "reviewer_jurisdiction",
    "event_classification",
    "proceeds_method",
    "proceeds_value",
    "basis_method",
    "basis_value",
    "evidence_reference",
    "resolution_status",
    "professional_attestation",
    "blocker_type",
    "asset",
    "year",
    "date",
    "quantity",
    "transaction_quantity",
    "source_file",
    "suspected_issue",
    "target_transaction_uid",
    "acquisition_date_method",
    "acquisition_date",
    "assumption_disclosure",
    "calculation_applied",
    "adjustment_transaction_uid",
    "calculation_receipt_json",
    "resolution_applied_at",
    "resolution_reversed_at",
    "reversal_note",
    "updated_at",
]
IMPORT_RECEIPT_COLUMNS = [
    "source",
    "source_sha256",
    "source_row",
    "source_transaction_id",
    "original_type",
    "asset",
    "source_quantity",
    "interpreted_quantity",
    "outcome",
    "reason",
    "affects_calculations",
    "input_reliability_status",
    "imported_type", "quantity", "gross_usd", "fee_usd", "net_usd",
    "repair_receipt", "previous_type", "recalculation_revision",
    "header_row", "data_start_row", "column_mapping_json", "duplicate_of_uid",
]


def _optional_cell(row, column):
    if column not in row:
        return None

    value = row[column]
    if pd.isna(value):
        return None

    return value


def _excel_datetime(value):
    if hasattr(value, "replace") and getattr(value, "tzinfo", None):
        return value.replace(tzinfo=None)

    return value


def _float_or_none(value):
    if value is None or value == "":
        return None

    try:
        if pd.isna(value):
            return None
    except TypeError:
        pass

    return float(value)


def _string_or_empty(value):
    if value is None:
        return ""

    try:
        if pd.isna(value):
            return ""
    except TypeError:
        pass

    return str(value)


def _bool_from_cell(value):
    if value in (True, 1):
        return True
    if value in (False, None, ""):
        return False

    normalized = str(value).strip().lower()
    return normalized in {"1", "true", "yes", "y", "on"}


def _first_row_value(row, *columns):
    for column in columns:
        value = _optional_cell(row, column)
        if value is not None:
            return value
    return None


def _restore_transaction_economics(transaction, row):
    transaction.set_economics(
        fee=_first_row_value(row, "_fee", "fee"),
        gross_usd_total=_first_row_value(row, "_gross_usd_total", "gross_usd_total"),
        net_usd_total=_first_row_value(row, "_net_usd_total", "net_usd_total"),
        fee_currency=_first_row_value(row, "fee_currency") or "USD",
        source_fee_amount=_first_row_value(row, "source_fee_amount"),
        source_row=_first_row_value(row, "source_row"),
        source_transaction_id=_first_row_value(row, "source_transaction_id") or "",
        economics_source=_first_row_value(row, "economics_source") or "spot_price",
        economics_warning=_first_row_value(row, "economics_warning") or "",
        source_notes=_first_row_value(row, "source_notes") or "",
        source_quantity_text=_first_row_value(row, "source_quantity_text") or "",
        source_usd_total=_first_row_value(row, "source_usd_total"),
        implied_usd_total=_first_row_value(row, "implied_usd_total"),
        value_variance_usd=_first_row_value(row, "value_variance_usd"),
        value_tolerance_usd=_first_row_value(row, "value_tolerance_usd"),
        input_reliability_status=(
            _first_row_value(row, "input_reliability_status") or "NOT_CHECKED"
        ),
        source_leg=_first_row_value(row, "source_leg") or "",
        source_event_type=_first_row_value(row, "source_event_type") or "",
    )
    return transaction


def _save_dir():
    save_dir = os.path.join(basedir, "saves")
    os.makedirs(save_dir, exist_ok=True)
    return save_dir


def _resource_file(filename):
    return os.path.join(resource_basedir, filename)

# Updated imports to reflect the new modular structure
from parsers import *
from filters import *
from linking import *
from utils import *
from functools import lru_cache

class Transactions:
    def __init__(self, view=None):
        self.revision_num = None
        self.saves = self.load_saves()
        self.index = 0
        self.conversions = []
        self.asset_objects = []
        self.import_warnings = []
        self.import_warning_reviews = []
        self.basis_review_notes = []
        self.tax_year_records = []
        self.tax_evidence_records = []
        self.work_order_reviews = []
        self.import_receipts = []

        if view is not None:
            self.transactions = self.load(view)
            self.view = view

        elif len(self.saves) > 0:
            view = self.saves[-1]['value']
            print(f"loading latest save {view}")

            self.transactions = self.load(view)
            self.view = view
        else:
            self.view = ""
            self.transactions = []
            self.revision_num = 0

    def __len__(self):
        return len(self.transactions)

    def __iter__(self):
        self.index = 0
        return self

    def __next__(self):
        try:
            result = self.transactions[self.index]
        except IndexError:
            raise StopIteration

        self.index += 1
        return result

    @property
    def links(self):
        links = set([
                link
                for trans in self.transactions
                for link in trans.links
                ])

        return links

    def load_saves(self):
        saves = []

        match_object = "saved_"

        view_num = 1
        saves_dir = _save_dir()
        for root, dirs, files in os.walk(saves_dir):
            for f in files:  # Corrected the incomplete for loop
                save_as_filename = os.path.join(saves_dir, f)
                if match_object in f and f.endswith('xlsx'):
                    description = ""
                    revision_num = None

                    # Check if the file is a valid zip file
                    if not zipfile.is_zipfile(save_as_filename):
                        print(f"File {save_as_filename} is not a zip file")
                        continue
                    workbook = load_workbook(filename=save_as_filename)
                    if 'Description' in workbook.sheetnames:
                        sheet = workbook['Description']
                        description = sheet.cell(column=1, row=1).value
                        revision_num = sheet.cell(column=2, row=1).value
                    else:
                        description = ""

                    workbook.close()
                    saves.append({
                        'label': save_as_filename,
                        'value': save_as_filename,
                        'description': description,
                        'revision_num': revision_num,
                        'modified_time': os.path.getmtime(save_as_filename),
                    })
                    view_num += 1

        saves.sort(key=lambda save: save['modified_time'])
        self.saves = saves

        return saves

    @property
    def assets(self):
        assets = set()

        for trans in self.transactions:
            if trans.symbol not in FIAT_ASSET_SYMBOLS:
                assets.add(trans.symbol)

        return assets

    def get_holdings(self, asset):
        asset = asset.upper()
        for asset_object in self.asset_objects:
            if asset_object.symbol == asset:
                return asset_object.holdings

        return None

    def set_holdings(self, asset, holdings):
        asset = asset.upper()
        holdings = float(holdings)

        for asset_object in self.asset_objects:
            if asset_object.symbol == asset:
                asset_object.holdings = holdings
                return asset_object

        asset_object = Asset(symbol=asset, holdings=holdings)
        self.asset_objects.append(asset_object)
        return asset_object

    def get_market_price(self, asset):
        asset = asset.upper()
        for asset_object in self.asset_objects:
            if asset_object.symbol == asset:
                return {
                    "price_usd": getattr(asset_object, "market_price_usd", None),
                    "as_of": getattr(asset_object, "market_price_as_of", ""),
                    "source": getattr(asset_object, "market_price_source", ""),
                }

        return {"price_usd": None, "as_of": "", "source": ""}

    def set_market_price(self, asset, price_usd, as_of="", source=""):
        asset = asset.upper()
        price_usd = _float_or_none(price_usd)

        asset_object = next(
            (item for item in self.asset_objects if item.symbol == asset),
            None,
        )
        if asset_object is None:
            asset_object = Asset(symbol=asset)
            self.asset_objects.append(asset_object)

        asset_object.market_price_usd = price_usd
        asset_object.market_price_as_of = _string_or_empty(as_of) if price_usd else ""
        asset_object.market_price_source = _string_or_empty(source) if price_usd else ""
        return asset_object

    def load(self, filename=None):
        # Check if the file is a valid zip file
        if not zipfile.is_zipfile(filename):
            raise zipfile.BadZipFile(f"File {filename} is not a zip file")

        workbook = load_workbook(filename=filename)
        if 'Description' in workbook.sheetnames:
            sheet = workbook['Description']
            description = sheet.cell(column=1, row=1).value
            revision_num = sheet.cell(column=2, row=1).value
            if revision_num is not None:
                self.revision_num = revision_num

        if 'Import Warnings' in workbook.sheetnames:
            warnings_sheet = workbook['Import Warnings']
            self.import_warnings = [
                row[0]
                for row in warnings_sheet.iter_rows(min_row=2, values_only=True)
                if row and row[0]
            ]
        else:
            self.import_warnings = []

        self.import_warning_reviews = self._load_import_warning_reviews(workbook)
        self.basis_review_notes = self._load_basis_review_notes(workbook)
        self.tax_year_records = self._load_tax_year_records(workbook)
        self.tax_evidence_records = self._load_tax_evidence_records(workbook)
        self.work_order_reviews = self._load_work_order_reviews(workbook)
        self.import_receipts = self._load_records_sheet(
            workbook,
            "Import Row Receipts",
            IMPORT_RECEIPT_COLUMNS,
        )
        for receipt in self.import_receipts:
            for field in ('quantity', 'gross_usd', 'fee_usd', 'net_usd'):
                receipt[field] = _float_or_none(receipt.get(field))
            for field in ('source_row', 'recalculation_revision'):
                value = _float_or_none(receipt.get(field))
                receipt[field] = int(value) if value is not None else None
            receipt['affects_calculations'] = _bool_from_cell(receipt.get('affects_calculations'))

        # Read Previously saved data into pandas df - Transactions
        trans_df = pd.read_excel(filename, sheet_name='All Transactions', converters = {'my_str_column': list})
        if trans_df.empty:
            # Evidence-only revisions written before any import have no transaction headers.
            trans_df = trans_df.reindex(columns=trans_df.columns.union(['trans_type', 'time_stamp'], sort=False))
        trans_df.reset_index(inplace=True)

        # Read Previously saved data into pandas df - Conversions
        conversion_df = pd.read_excel(filename, sheet_name='Conversions', converters = {'my_str_column': list})
        conversion_df.reset_index(inplace=True)

        # Read Previously saved data into pandas df - Assets
        asset_df = pd.read_excel(filename, sheet_name='Assets', converters = {'my_str_column': list})

        # Read Previously saved data into pandas df - Links
        if 'Links' in workbook.sheetnames:
            links_df = pd.read_excel(filename, sheet_name='Links', converters = {'my_str_column': list})
        else:
            links_df = pd.DataFrame()

        # Split Buys and Sells into separate df's
        sell_df = trans_df[(trans_df['trans_type'] == 'sell')].copy()
        buy_df = trans_df[(trans_df['trans_type'] == 'buy')].copy()
        send_df = trans_df[(trans_df['trans_type'] == 'send')].copy()
        receive_df = trans_df[(trans_df['trans_type'] == 'receive')].copy()

        send_df.reset_index(inplace=True)
        sell_df.reset_index(inplace=True)
        buy_df.reset_index(inplace=True)
        receive_df.reset_index(inplace=True)

        sell_df.sort_values(by='time_stamp', inplace=True)
        buy_df.sort_values(by='time_stamp', inplace=True)
        send_df.sort_values(by='time_stamp', inplace=True)
        receive_df.sort_values(by='time_stamp', inplace=True)

        # Objects >
        sells = []
        buys = []
        sends = []
        receives = []
        conversions = []
        asset_objects = []

        # Load Transactions into Objects
        # Load Sells
        for index, row in sell_df.iterrows():
            trans_obj = Sell(symbol=row['symbol'], quantity=row['quantity'], time_stamp=row['time_stamp'], usd_spot=row['usd_spot'], source=row['source'], uid=_optional_cell(row, 'uid'))
            _restore_transaction_economics(trans_obj, row)
            sells.append(trans_obj)

        # Load Buys
        for index, row in buy_df.iterrows():
            trans_obj = Buy(symbol=row['symbol'], quantity=row['quantity'], time_stamp=row['time_stamp'], usd_spot=row['usd_spot'],  source=row['source'], uid=_optional_cell(row, 'uid'))
            _restore_transaction_economics(trans_obj, row)
            buys.append(trans_obj)

        # Load Sends
        for index, row in send_df.iterrows():
            sends.append(_restore_transaction_economics(
                Send(symbol=row['symbol'], quantity=row['quantity'], time_stamp=row['time_stamp'], usd_spot=row['usd_spot'],  source=row['source'], uid=_optional_cell(row, 'uid')),
                row,
            ))

        # Load Receives
        for index, row in receive_df.iterrows():
            receives.append(_restore_transaction_economics(
                Receive(symbol=row['symbol'], quantity=row['quantity'], time_stamp=row['time_stamp'], usd_spot=row['usd_spot'], source=row['source'], uid=_optional_cell(row, 'uid')),
                row,
            ))

        # Load Conversions
        for index, row in conversion_df.iterrows():
            conversions.append(Conversion(
                input_trans_type=row['input_trans_type'],
                output_trans_type=row['output_trans_type'],
                input_symbol=row['symbol'],
                input_quantity=row['quantity'],
                input_time_stamp=row['time_stamp'],
                input_usd_spot=row['usd_spot'],
                input_usd_total=row['usd_total'],
                reason=row['reason'],
                source=row['source']
                )
            )

        # load Assets
        holdings_column = (
            "holdings"
            if "holdings" in asset_df.columns
            else LEGACY_ASSET_HOLDINGS_COLUMN
        )
        for index, row in asset_df.iterrows():
            asset_objects.append(Asset(
                symbol=row['symbol'],
                holdings=row[holdings_column],
                market_price_usd=_optional_cell(row, "market_price_usd"),
                market_price_as_of=_optional_cell(row, "market_price_as_of"),
                market_price_source=_optional_cell(row, "market_price_source"),
            ))

        self.asset_objects = asset_objects
        imported_transactions = buys + sells + sends + receives

        # Duplicates check
        transactions = set()
        for trans in imported_transactions:
            transactions.add(trans)

        # Multi-Link Indicators
        for trans in transactions:
            trans.update_linked_transactions()
            trans.set_multi_link()

        self.transactions = list(transactions)
        self.conversions = conversions

        # Re-import Re-Create Links
        print(f"Recreating links from {filename}...") # Add logging
        links_created_count = 0
        links_skipped_count = 0
        transactions_by_uid = {
            str(trans.uid): trans
            for trans in self.transactions
            if getattr(trans, 'uid', None)
        }
        for index, row in links_df.iterrows():
            buy_repr = row['buy'].strip("'") # Reads the __repr__ string like '2021-01-15 10:00:00 0.5'
            sell_repr = row['sell'].strip("'") # Reads the __repr__ string
            quantity_str = row['quantity'] # Reads quantity from Excel

            # Convert quantity string to float, handle potential errors
            try:
                # Ensure quantity_str is treated as string before float conversion
                quantity = float(str(quantity_str))
            except ValueError:
                print(f"  Warning: Could not convert link quantity '{quantity_str}' to float for link between {buy_repr} and {sell_repr}. Skipping link.")
                links_skipped_count += 1
                continue
            except TypeError:
                 print(f"  Warning: Invalid type for link quantity '{quantity_str}' ({type(quantity_str)}). Skipping link.")
                 links_skipped_count += 1
                 continue

            buy_obj = None
            sell_obj = None
            buy_uid = _optional_cell(row, 'buy_uid')
            sell_uid = _optional_cell(row, 'sell_uid')

            if buy_uid and sell_uid:
                buy_obj = transactions_by_uid.get(str(buy_uid))
                sell_obj = transactions_by_uid.get(str(sell_uid))

            if not buy_obj or not sell_obj:
                # Find transaction objects by name (repr string) for older saved files.
                # Using trans.name which is f"{time_stamp} {self.quantity}"
                for trans in self.transactions: # self.transactions contains objects created earlier
                    # Use a direct string comparison for the name/repr
                    if trans.name == sell_repr:
                        if trans.trans_type == 'sell':
                            sell_obj = trans
                    elif trans.name == buy_repr:
                        if trans.trans_type == 'buy':
                            buy_obj = trans
                    if buy_obj and sell_obj:
                        break # Found both

            if sell_obj and buy_obj:
                try:
                    # Ensure quantity is significantly positive before linking (use epsilon)
                    if quantity <= 1e-9:
                         print(f"  Warning: Skipping link with near-zero quantity ({quantity}) between {buy_repr} and {sell_repr}.")
                         links_skipped_count += 1
                         continue

                    # Call link_transaction - this calls Link.__init__ internally
                    link = sell_obj.link_transaction(buy_obj, link_quantity=quantity)
                    link.proceeds_override = _float_or_none(_optional_cell(row, 'proceeds_override'))
                    link.cost_basis_override = _float_or_none(_optional_cell(row, 'cost_basis_override'))
                    link.resolution_item_id = _string_or_empty(_optional_cell(row, 'resolution_item_id'))
                    link.refresh_prices()
                    links_created_count += 1

                except ValueError as e:
                     # Catch the specific error from Link.__init__ and provide more context
                     print(f"\n--- ERROR Recreating Link from Saved File ---")
                     print(f"  File: {filename}")
                     print(f"  Link Index: {index}")
                     print(f"  Link Quantity from file: {quantity_str} -> {quantity}")
                     print(f"  Buy Trans Repr: {buy_repr}")
                     print(f"  Sell Trans Repr: {sell_repr}")
                     if buy_obj:
                         print(f"  Buy Obj Found: ID={buy_obj.id}, Current Unlinked: {buy_obj.unlinked_quantity:.8f}, Total Qty: {buy_obj.quantity:.8f}")
                     else:
                         print(f"  Buy Obj NOT Found for repr: {buy_repr}")
                     if sell_obj:
                         print(f"  Sell Obj Found: ID={sell_obj.id}, Current Unlinked: {sell_obj.unlinked_quantity:.8f}, Total Qty: {sell_obj.quantity:.8f}")
                     else:
                         print(f"  Sell Obj NOT Found for repr: {sell_repr}")
                     print(f"  Original Error: {e}")
                     print(f"---------------------------------------------\n")
                     links_skipped_count += 1
                     # Decide whether to raise or just continue
                     # raise e # Re-raise to stop execution as before
                     print("Continuing load process despite error...") # Or just log and continue

                except Exception as e:
                     print(f"  Unexpected error recreating link between {buy_repr} and {sell_repr}: {e}")
                     links_skipped_count += 1
                     # Handle other potential errors during linking

            else:
                print(f"  Warning: Could not find matching buy/sell objects for link between {buy_repr} and {sell_repr}. Skipping link.")
                links_skipped_count += 1

        print(f"Finished recreating links: {links_created_count} created, {links_skipped_count} skipped/errors.") # Add summary logging
        return list(transactions)

    def _load_records_sheet(self, workbook, sheet_name, columns):
        if sheet_name not in workbook.sheetnames:
            return []

        sheet = workbook[sheet_name]
        headers = [
            str(cell.value).strip()
            for cell in sheet[1]
            if cell.value is not None
        ]
        records = []

        for values in sheet.iter_rows(min_row=2, values_only=True):
            row = dict(zip(headers, values))
            if not any(row.get(column) not in (None, "") for column in columns):
                continue

            records.append({
                column: _string_or_empty(row.get(column))
                for column in columns
            })

        return records

    def _load_tax_evidence_records(self, workbook):
        records = self._load_records_sheet(
            workbook,
            "Tax Evidence Records",
            TAX_EVIDENCE_RECORD_COLUMNS,
        )
        normalized_records = []
        for record in records:
            year = record.get("year")
            if year not in (None, ""):
                try:
                    year = int(float(year))
                except (TypeError, ValueError):
                    year = None

            evidence_type = _string_or_empty(record.get("evidence_type")) or "other"
            evidence_label = _string_or_empty(record.get("evidence_label"))
            evidence_path = _string_or_empty(record.get("evidence_path"))
            copy_to_packet = _bool_from_cell(record.get("copy_to_packet"))
            notes = _string_or_empty(record.get("notes"))
            evidence_id = _string_or_empty(record.get("evidence_id")) or self._tax_evidence_id(
                year,
                evidence_type,
                evidence_label,
                evidence_path,
            )
            normalized_records.append({
                "evidence_id": evidence_id,
                "year": year,
                "evidence_type": evidence_type,
                "evidence_label": evidence_label,
                "evidence_path": evidence_path,
                "copy_to_packet": copy_to_packet,
                "notes": notes,
                "reviewed_facts_json": _string_or_empty(record.get('reviewed_facts_json')),
                "detection_reviewed_at": _string_or_empty(record.get('detection_reviewed_at')),
                "detection_source_sha256": _string_or_empty(record.get('detection_source_sha256')),
                "updated_at": _string_or_empty(record.get("updated_at")),
            })

        normalized_records.sort(
            key=lambda record: (
                -(record["year"] or 0),
                record["evidence_type"],
                record["evidence_label"],
                record["evidence_path"],
            )
        )
        return normalized_records

    def _load_import_warning_reviews(self, workbook):
        return self._load_records_sheet(
            workbook,
            "Import Warning Reviews",
            IMPORT_WARNING_REVIEW_COLUMNS,
        )

    def _load_basis_review_notes(self, workbook):
        records = self._load_records_sheet(
            workbook,
            "Basis Review Notes",
            BASIS_REVIEW_NOTE_COLUMNS,
        )
        for record in records:
            record["asset"] = str(record.get("asset", "")).upper()

        return records

    def _load_work_order_reviews(self, workbook):
        return self._load_records_sheet(
            workbook,
            "Work Order Reviews",
            WORK_ORDER_REVIEW_COLUMNS,
        )

    def _load_tax_year_records(self, workbook):
        if 'Tax Year Records' not in workbook.sheetnames:
            return []

        sheet = workbook['Tax Year Records']
        headers = [
            str(cell.value).strip()
            for cell in sheet[1]
            if cell.value is not None
        ]
        records = []

        for values in sheet.iter_rows(min_row=2, values_only=True):
            row = dict(zip(headers, values))
            year = row.get("year")
            if year is None or year == "":
                continue

            try:
                year = int(float(year))
            except (TypeError, ValueError):
                continue

            records.append({
                "year": year,
                "reported_proceeds": _float_or_none(row.get("reported_proceeds")),
                "reported_cost_basis": _float_or_none(row.get("reported_cost_basis")),
                "reported_gain_loss": _float_or_none(row.get("reported_gain_loss")),
                "tax_paid": _float_or_none(row.get("tax_paid")),
                "totals_scope": _string_or_empty(row.get('totals_scope')) or 'unconfirmed',
                "reported_short_gain_loss": _float_or_none(row.get('reported_short_gain_loss')),
                "reported_long_gain_loss": _float_or_none(row.get('reported_long_gain_loss')),
                "tax_paid_scope": _string_or_empty(row.get('tax_paid_scope')) or 'unconfirmed',
                "filing_status": _string_or_empty(row.get("filing_status")) or "Filed",
                "evidence_reference": _string_or_empty(row.get("evidence_reference")),
                "notes": _string_or_empty(row.get("notes")),
                "updated_at": _string_or_empty(row.get("updated_at")),
            })

        records.sort(key=lambda record: record["year"], reverse=True)
        return records

    def get_import_warning_review(self, warning):
        warning = str(warning or "")
        for record in getattr(self, "import_warning_reviews", []) or []:
            if str(record.get("warning", "")) == warning:
                return record

        return None

    def set_import_warning_review(self, warning, decision="", note=""):
        warning = str(warning or "")
        record = {
            "warning": warning,
            "decision": str(decision or "").strip(),
            "note": str(note or "").strip(),
            "updated_at": strftime("%Y-%m-%d %H:%M:%S"),
        }

        records = [
            existing
            for existing in getattr(self, "import_warning_reviews", []) or []
            if str(existing.get("warning", "")) != warning
        ]
        records.append(record)
        self.import_warning_reviews = records
        return record

    def get_basis_review_note(self, asset):
        asset = str(asset or "").upper()
        for record in getattr(self, "basis_review_notes", []) or []:
            if str(record.get("asset", "")).upper() == asset:
                return record

        return None

    def set_basis_review_note(self, asset, status="needs_research", note=""):
        asset = str(asset or "").upper()
        record = {
            "asset": asset,
            "status": str(status or "needs_research").strip(),
            "note": str(note or "").strip(),
            "updated_at": strftime("%Y-%m-%d %H:%M:%S"),
        }

        records = [
            existing
            for existing in getattr(self, "basis_review_notes", []) or []
            if str(existing.get("asset", "")).upper() != asset
        ]
        records.append(record)
        records.sort(key=lambda item: item["asset"])
        self.basis_review_notes = records
        return record

    def get_work_order_review(self, item_id):
        item_id = str(item_id or "")
        for record in getattr(self, "work_order_reviews", []) or []:
            if str(record.get("item_id", "")) == item_id:
                return record

        return None

    def set_work_order_review(
        self,
        item_id,
        decision="",
        note="",
        cpa_question="",
        reviewer_name=None,
        reviewer_role=None,
        direction_date=None,
        direction_entered_by=None,
        reviewer_credential=None,
        reviewer_jurisdiction=None,
        event_classification=None,
        proceeds_method=None,
        proceeds_value=None,
        basis_method=None,
        basis_value=None,
        evidence_reference=None,
        resolution_status=None,
        professional_attestation=None,
        blocker_type=None,
        asset=None,
        year=None,
        date=None,
        quantity=None,
        transaction_quantity=None,
        source_file=None,
        suspected_issue=None,
        target_transaction_uid=None,
        acquisition_date_method=None,
        acquisition_date=None,
        assumption_disclosure=None,
        calculation_applied=None,
        adjustment_transaction_uid=None,
        calculation_receipt_json=None,
        resolution_applied_at=None,
        resolution_reversed_at=None,
        reversal_note=None,
    ):
        item_id = str(item_id or "")
        existing = self.get_work_order_review(item_id) or {}

        def preserved_value(value, field):
            if value is None:
                return str(existing.get(field) or "").strip()
            return str(value or "").strip()

        record = {
            "item_id": item_id,
            "decision": str(decision or "").strip(),
            "note": str(note or "").strip(),
            "cpa_question": str(cpa_question or "").strip(),
            "reviewer_name": preserved_value(reviewer_name, "reviewer_name"),
            "reviewer_role": preserved_value(reviewer_role, "reviewer_role"),
            "direction_date": preserved_value(direction_date, "direction_date"),
            "direction_entered_by": preserved_value(
                direction_entered_by,
                "direction_entered_by",
            ),
            "reviewer_credential": preserved_value(
                reviewer_credential,
                "reviewer_credential",
            ),
            "reviewer_jurisdiction": preserved_value(
                reviewer_jurisdiction,
                "reviewer_jurisdiction",
            ),
            "event_classification": preserved_value(event_classification, "event_classification"),
            "proceeds_method": preserved_value(proceeds_method, "proceeds_method"),
            "proceeds_value": preserved_value(proceeds_value, "proceeds_value"),
            "basis_method": preserved_value(basis_method, "basis_method"),
            "basis_value": preserved_value(basis_value, "basis_value"),
            "evidence_reference": preserved_value(evidence_reference, "evidence_reference"),
            "resolution_status": preserved_value(resolution_status, "resolution_status"),
            "professional_attestation": preserved_value(
                professional_attestation,
                "professional_attestation",
            ),
            "blocker_type": preserved_value(blocker_type, "blocker_type"),
            "asset": preserved_value(asset, "asset"),
            "year": preserved_value(year, "year"),
            "date": preserved_value(date, "date"),
            "quantity": preserved_value(quantity, "quantity"),
            "transaction_quantity": preserved_value(
                transaction_quantity,
                "transaction_quantity",
            ),
            "source_file": preserved_value(source_file, "source_file"),
            "suspected_issue": preserved_value(suspected_issue, "suspected_issue"),
            "target_transaction_uid": preserved_value(
                target_transaction_uid,
                "target_transaction_uid",
            ),
            "acquisition_date_method": preserved_value(
                acquisition_date_method,
                "acquisition_date_method",
            ),
            "acquisition_date": preserved_value(acquisition_date, "acquisition_date"),
            "assumption_disclosure": preserved_value(
                assumption_disclosure,
                "assumption_disclosure",
            ),
            "calculation_applied": preserved_value(
                calculation_applied,
                "calculation_applied",
            ),
            "adjustment_transaction_uid": preserved_value(
                adjustment_transaction_uid,
                "adjustment_transaction_uid",
            ),
            "calculation_receipt_json": preserved_value(
                calculation_receipt_json,
                "calculation_receipt_json",
            ),
            "resolution_applied_at": preserved_value(
                resolution_applied_at,
                "resolution_applied_at",
            ),
            "resolution_reversed_at": preserved_value(
                resolution_reversed_at,
                "resolution_reversed_at",
            ),
            "reversal_note": preserved_value(reversal_note, "reversal_note"),
            "updated_at": strftime("%Y-%m-%d %H:%M:%S"),
        }

        records = [
            existing
            for existing in getattr(self, "work_order_reviews", []) or []
            if str(existing.get("item_id", "")) != item_id
        ]
        records.append(record)
        records.sort(key=lambda item: item["item_id"])
        self.work_order_reviews = records
        return record

    def reverse_work_order_resolution(self, item_id, note=""):
        review = self.get_work_order_review(item_id)
        if not review or str(review.get("calculation_applied") or "") != "Yes":
            raise ValueError("This professional resolution is not currently applied.")

        adjustment_uid = str(review.get("adjustment_transaction_uid") or "")
        adjustment = next(
            (transaction for transaction in self.transactions if transaction.uid == adjustment_uid),
            None,
        )
        if adjustment is None:
            raise ValueError("The adjustment lot could not be found. Restore the prior revision instead.")

        links_to_remove = [
            link
            for link in list(adjustment.links)
            if getattr(link, "resolution_item_id", "") == str(item_id)
            or getattr(link.buy, "uid", "") == adjustment_uid
        ]
        for link in links_to_remove:
            if link in link.buy.links:
                link.buy.links.remove(link)
            if link in link.sell.links:
                link.sell.links.remove(link)
            link.buy.update_linked_transactions()
            link.sell.update_linked_transactions()
            link.buy.set_multi_link()
            link.sell.set_multi_link()

        self.transactions.remove(adjustment)
        self.conversions = [
            conversion
            for conversion in self.conversions
            if f"work order {item_id}" not in str(getattr(conversion, "reason", ""))
        ]
        return self.set_work_order_review(
            item_id,
            decision="needs_research",
            note=review.get("note", ""),
            cpa_question=review.get("cpa_question", ""),
            resolution_status="draft_research",
            calculation_applied="Reversed",
            adjustment_transaction_uid="",
            resolution_reversed_at=strftime("%Y-%m-%d %H:%M:%S"),
            reversal_note=str(note or "Professional resolution reversed by user."),
        )

    def get_tax_year_record(self, year):
        year = int(year)
        for record in getattr(self, "tax_year_records", []):
            if int(record.get("year")) == year:
                return record

        return None

    def set_tax_year_record(
        self,
        year,
        reported_proceeds=None,
        reported_cost_basis=None,
        reported_gain_loss=None,
        tax_paid=None,
        filing_status="Filed",
        evidence_reference="",
        notes="",
        totals_scope=None,
        reported_short_gain_loss=None,
        reported_long_gain_loss=None,
        tax_paid_scope=None,
    ):
        previous = self.get_tax_year_record(year) or {}
        record = {
            "year": int(year),
            "reported_proceeds": _float_or_none(reported_proceeds),
            "reported_cost_basis": _float_or_none(reported_cost_basis),
            "reported_gain_loss": _float_or_none(reported_gain_loss),
            "tax_paid": _float_or_none(tax_paid),
            "filing_status": filing_status or "Filed",
            "evidence_reference": evidence_reference or "",
            "notes": notes or "",
            "updated_at": strftime("%Y-%m-%d %H:%M:%S"),
            "totals_scope": totals_scope or previous.get('totals_scope', 'unconfirmed'),
            "reported_short_gain_loss": _float_or_none(reported_short_gain_loss) if reported_short_gain_loss is not None else previous.get('reported_short_gain_loss'),
            "reported_long_gain_loss": _float_or_none(reported_long_gain_loss) if reported_long_gain_loss is not None else previous.get('reported_long_gain_loss'),
            "tax_paid_scope": tax_paid_scope or previous.get('tax_paid_scope', 'unconfirmed'),
        }

        records = [
            existing
            for existing in getattr(self, "tax_year_records", [])
            if int(existing.get("year")) != record["year"]
        ]
        records.append(record)
        records.sort(key=lambda item: item["year"], reverse=True)
        self.tax_year_records = records
        return record

    def _tax_evidence_id(self, year, evidence_type, evidence_label, evidence_path):
        identity = "|".join([
            str(year or ""),
            str(evidence_type or ""),
            os.path.normcase(os.path.abspath(str(evidence_path or ""))) if evidence_path else "",
            str(evidence_label or ""),
        ])
        return hashlib.sha256(identity.encode("utf-8")).hexdigest()[:16]

    def set_tax_evidence_record(
        self,
        year=None,
        evidence_type="other",
        evidence_label="",
        evidence_path="",
        copy_to_packet=False,
        notes="",
        evidence_id=None,
        reviewed_facts_json=None,
        detection_reviewed_at=None,
        detection_source_sha256=None,
    ):
        if year in (None, ""):
            normalized_year = None
        else:
            normalized_year = int(year)

        record = {
            "evidence_id": evidence_id or self._tax_evidence_id(
                normalized_year,
                evidence_type,
                evidence_label,
                evidence_path,
            ),
            "year": normalized_year,
            "evidence_type": evidence_type or "other",
            "evidence_label": evidence_label or "",
            "evidence_path": evidence_path or "",
            "copy_to_packet": bool(copy_to_packet),
            "notes": notes or "",
            "updated_at": strftime("%Y-%m-%d %H:%M:%S"),
        }

        existing = next((item for item in getattr(self, 'tax_evidence_records', [])
                         if item.get('evidence_id') == record['evidence_id']), {})
        record['reviewed_facts_json'] = (reviewed_facts_json if reviewed_facts_json is not None
                                         else existing.get('reviewed_facts_json', ''))
        for field, value in (('detection_reviewed_at', detection_reviewed_at),
                             ('detection_source_sha256', detection_source_sha256)):
            record[field] = value if value is not None else existing.get(field, '')

        records = [
            existing
            for existing in getattr(self, "tax_evidence_records", []) or []
            if str(existing.get("evidence_id")) != record["evidence_id"]
        ]
        records.append(record)
        records.sort(
            key=lambda item: (
                -(item["year"] or 0),
                item["evidence_type"],
                item["evidence_label"],
                item["evidence_path"],
            )
        )
        self.tax_evidence_records = records
        return record

    def save(self, description=None):
        save_as_filename = os.path.join(_save_dir(), f"saved_{strftime('Y%Y-M%m-D%d_H%H-M%M-S%S')}.xlsx")

        # Make sure all transactions are properly updated before saving
        for trans in self.transactions:
            trans.update_linked_transactions()
            trans.set_multi_link()
            # Remove timezone info to prevent Excel issues
            if hasattr(trans.time_stamp, 'replace') and trans.time_stamp.tzinfo is not None:
                trans.time_stamp = trans.time_stamp.replace(tzinfo=None)

            # Update link timestamps too
            for link in trans.links:
                if hasattr(link.buy.time_stamp, 'replace') and link.buy.time_stamp.tzinfo is not None:
                    link.buy.time_stamp = link.buy.time_stamp.replace(tzinfo=None)
                if hasattr(link.sell.time_stamp, 'replace') and link.sell.time_stamp.tzinfo is not None:
                    link.sell.time_stamp = link.sell.time_stamp.replace(tzinfo=None)

        # Create DataFrames from transaction data
        trans_df = pd.DataFrame([vars(s) for s in self.transactions])
        conversion_df = pd.DataFrame([vars(s) for s in self.conversions])
        asset_df = pd.DataFrame([vars(s) for s in self.asset_objects])
        import_warning_reviews_df = pd.DataFrame(
            getattr(self, "import_warning_reviews", []),
            columns=IMPORT_WARNING_REVIEW_COLUMNS,
        )
        basis_review_notes_df = pd.DataFrame(
            getattr(self, "basis_review_notes", []),
            columns=BASIS_REVIEW_NOTE_COLUMNS,
        )
        tax_year_records_df = pd.DataFrame(
            getattr(self, "tax_year_records", []),
            columns=TAX_YEAR_RECORD_COLUMNS,
        )
        tax_evidence_records_df = pd.DataFrame(
            getattr(self, "tax_evidence_records", []),
            columns=TAX_EVIDENCE_RECORD_COLUMNS,
        )
        work_order_reviews_df = pd.DataFrame(
            getattr(self, "work_order_reviews", []),
            columns=WORK_ORDER_REVIEW_COLUMNS,
        )
        import_receipts_df = pd.DataFrame(
            getattr(self, "import_receipts", []),
            columns=IMPORT_RECEIPT_COLUMNS,
        )

        # Extract all links to ensure they're saved properly
        links_data = []
        for l in self.links:
            links_data.append({
                'id': l.symbol,
                'quantity': str(l.quantity),
                'buy_uid': getattr(l.buy, 'uid', None),
                'sell_uid': getattr(l.sell, 'uid', None),
                'buy': str(l.buy),
                'sell': str(l.sell),
                'symbol': l.symbol,
                'proceeds_override': getattr(l, 'proceeds_override', None),
                'cost_basis_override': getattr(l, 'cost_basis_override', None),
                'resolution_item_id': getattr(l, 'resolution_item_id', ''),
            })
        links_df = pd.DataFrame(links_data)

        # Write all data to Excel file with pandas for consistent formatting
        with pd.ExcelWriter(save_as_filename, engine='xlsxwriter') as writer:
            trans_df.to_excel(writer, sheet_name="All Transactions")
            conversion_df.to_excel(writer, sheet_name="Conversions")
            asset_df.to_excel(writer, sheet_name="Assets")

            links_df.to_excel(writer, sheet_name="Links")
            import_warning_reviews_df.to_excel(writer, sheet_name="Import Warning Reviews", index=False)
            basis_review_notes_df.to_excel(writer, sheet_name="Basis Review Notes", index=False)
            tax_year_records_df.to_excel(writer, sheet_name="Tax Year Records", index=False)
            tax_evidence_records_df.to_excel(writer, sheet_name="Tax Evidence Records", index=False)
            work_order_reviews_df.to_excel(writer, sheet_name="Work Order Reviews", index=False)
            import_receipts_df.to_excel(writer, sheet_name="Import Row Receipts", index=False)

        # Open file to add description and update revision number
        workbook = load_workbook(filename=save_as_filename)

        # Add description sheet
        sheet = workbook.create_sheet('Description')
        sheet.cell(row=1, column=1, value=description)
        revision_num = self.revision_num
        if revision_num is None:
            revision_num = 0
        next_revision_num = revision_num + 1
        sheet.cell(row=1, column=2, value=next_revision_num)

        if getattr(self, 'import_warnings', None):
            warnings_sheet = workbook.create_sheet('Import Warnings')
            warnings_sheet.cell(row=1, column=1, value='Warning')
            for row_num, warning in enumerate(self.import_warnings, start=2):
                warnings_sheet.cell(row=row_num, column=1, value=warning)

        # Save and close
        workbook.save(save_as_filename)
        workbook.close()

        print(f"{'[' + description + ']' if description else ''} Saving to {save_as_filename}")

        # Update internal state
        self.saves = self.load_saves()
        self.view = save_as_filename
        self.revision_num = next_revision_num

        return save_as_filename

    def _write_export_status_sheet(self, workbook, readiness=None):
        from app.services.packet_plan_service import material_assumption_rows

        readiness = readiness or get_audit_readiness_summary(self)
        sheet = workbook.create_sheet("Packet Status", 0)
        is_ready = bool(readiness.get("is_ready"))
        title = (
            "RECONCILIATION COMPLETE - PROFESSIONAL REVIEW REQUIRED"
            if is_ready
            else "DRAFT - NOT FILING READY"
        )
        title_cell = sheet["A1"]
        title_cell.value = title
        title_cell.font = Font(bold=True, size=16)

        rows = [
            ("Readiness status", readiness.get("status", "")),
            ("Summary", readiness.get("summary", "")),
            ("Next action", readiness.get("next_action", "")),
            ("Generated by", "Gainz local workbook export"),
            ("Important", "Documentation support only. Review source records before filing."),
            ("Calculation scope", (readiness.get('calculation_scope') or {}).get('status', 'Linked records only')),
            ("Unlinked sale transactions", (readiness.get('calculation_scope') or {}).get('sales_missing_basis_count', 0)),
        ]
        input_reliability = readiness.get("input_reliability") or {}
        if not input_reliability.get("passed", True):
            rows.append((
                "INPUT RELIABILITY",
                "FAILED - Sales and Form 8949 calculation sheets are suppressed until source import errors are corrected.",
            ))
        for row_index, (label, value) in enumerate(rows, start=3):
            sheet.cell(row=row_index, column=1).value = label
            sheet.cell(row=row_index, column=1).font = Font(bold=True)
            sheet.cell(row=row_index, column=2).value = value

        write_row = 10
        sheet.cell(row=write_row, column=1).value = "Open blockers"
        sheet.cell(row=write_row, column=1).font = Font(bold=True)
        write_row += 1
        blockers = readiness.get("blockers") or []
        if blockers:
            for blocker in blockers:
                sheet.cell(row=write_row, column=1).value = blocker
                write_row += 1
        else:
            sheet.cell(row=write_row, column=1).value = "None"
            write_row += 1

        write_row += 1
        sheet.cell(row=write_row, column=1).value = "Open warnings"
        sheet.cell(row=write_row, column=1).font = Font(bold=True)
        write_row += 1
        warnings = readiness.get("warnings") or []
        if warnings:
            for warning in warnings:
                sheet.cell(row=write_row, column=1).value = warning
                write_row += 1
        else:
            sheet.cell(row=write_row, column=1).value = "None"

        write_row += 2
        sheet.cell(row=write_row, column=1).value = "Material inputs and assumptions"
        sheet.cell(row=write_row, column=1).font = Font(bold=True)
        write_row += 1
        assumptions = material_assumption_rows(self)
        if assumptions:
            for assumption in assumptions:
                sheet.cell(row=write_row, column=1).value = assumption.get("category", "Assumption")
                sheet.cell(row=write_row, column=2).value = (
                    f"{assumption.get('title', '')}: {assumption.get('detail', '')} "
                    f"[{assumption.get('status', '')}]"
                ).strip()
                write_row += 1
        else:
            sheet.cell(row=write_row, column=1).value = "None recorded"

        sheet.column_dimensions["A"].width = 28
        sheet.column_dimensions["B"].width = 110

    def _write_cpa_resolution_sheet(self, workbook):
        from app.services.packet_plan_service import (
            CPA_ACQUISITION_DATE_METHODS,
            CPA_BASIS_METHODS,
            CPA_EVENT_CLASSIFICATIONS,
            CPA_PROCEEDS_METHODS,
            CPA_RESOLUTION_STATUSES,
            CPA_REVIEWER_ROLES,
            WORK_ORDER_REVIEW_DECISIONS,
        )

        sheet = workbook.create_sheet("Professional Workpapers", 1)
        sheet["A1"] = "Professional Workpapers"
        sheet["A1"].font = Font(bold=True, size=16)
        sheet["A2"] = (
            "These rows preserve professional assumptions and evidence separately from imported transaction facts. "
            "A blank acquisition date paired with the conservative short-term method means the date was not recovered."
        )

        columns = [
            ("item_id", "Item ID"),
            ("decision", "Decision"),
            ("asset", "Asset"),
            ("date", "Disposition Date"),
            ("quantity", "Quantity"),
            ("reviewer_name", "Reviewer"),
            ("reviewer_role", "Reviewer Role"),
            ("resolution_status", "Resolution Status"),
            ("event_classification", "Event Classification"),
            ("proceeds_method", "Proceeds Method"),
            ("proceeds_value", "Proceeds / Amount Realized"),
            ("basis_method", "Basis Method"),
            ("basis_value", "Adjusted Basis"),
            ("acquisition_date_method", "Acquisition-Date Method"),
            ("acquisition_date", "Acquisition Date"),
            ("assumption_disclosure", "Assumption Disclosure"),
            ("evidence_reference", "Evidence / Workpaper"),
            ("professional_attestation", "Professional Attestation"),
            ("direction_date", "Direction Date"),
            ("direction_entered_by", "Direction Entered By"),
            ("reviewer_credential", "Credential Entered By User"),
            ("reviewer_jurisdiction", "Jurisdiction Entered By User"),
            ("calculation_applied", "Applied To Calculations"),
            ("target_transaction_uid", "Target Sale ID"),
            ("adjustment_transaction_uid", "Adjustment Lot ID"),
            ("calculation_receipt_json", "Before / After Calculation Receipt"),
            ("resolution_applied_at", "Applied At"),
            ("resolution_reversed_at", "Reversed At"),
            ("reversal_note", "Reversal Note"),
        ]
        for column_index, (_field, label) in enumerate(columns, start=1):
            cell = sheet.cell(row=4, column=column_index, value=label)
            cell.font = Font(bold=True)

        label_maps = {
            "decision": WORK_ORDER_REVIEW_DECISIONS,
            "reviewer_role": CPA_REVIEWER_ROLES,
            "resolution_status": CPA_RESOLUTION_STATUSES,
            "event_classification": CPA_EVENT_CLASSIFICATIONS,
            "proceeds_method": CPA_PROCEEDS_METHODS,
            "basis_method": CPA_BASIS_METHODS,
            "acquisition_date_method": CPA_ACQUISITION_DATE_METHODS,
        }
        reviews = [
            review
            for review in getattr(self, "work_order_reviews", []) or []
            if review.get("calculation_applied") or review.get("resolution_status")
        ]
        for row_index, review in enumerate(reviews, start=5):
            for column_index, (field, _label) in enumerate(columns, start=1):
                value = review.get(field, "")
                if field in label_maps:
                    value = label_maps[field].get(value, value)
                sheet.cell(row=row_index, column=column_index, value=value)

        for column_index in range(1, len(columns) + 1):
            sheet.column_dimensions[get_column_letter(column_index)].width = 22
        sheet.column_dimensions["P"].width = 80
        sheet.column_dimensions["Q"].width = 45

    def _write_import_economics_sheet(self, workbook):
        sheet = workbook.create_sheet("Import Economics", 2)
        sheet["A1"] = "Imported Transaction Economics"
        sheet["A1"].font = Font(bold=True, size=16)
        sheet["A2"] = (
            "Gross values, source fees, and net tax values preserved from imported rows. "
            "Review any Economic Warning before relying on generated totals."
        )
        columns = [
            ("source_file", "Source File"),
            ("source_row", "Source Row"),
            ("source_transaction_id", "Source Transaction ID"),
            ("date", "Date"),
            ("transaction_type", "Transaction Type"),
            ("asset", "Asset"),
            ("quantity", "Quantity"),
            ("source_quantity", "Source Quantity"),
            ("interpreted_quantity", "Interpreted Quantity"),
            ("usd_spot", "USD Spot"),
            ("gross_usd", "Gross USD"),
            ("fee_usd", "Fee USD"),
            ("source_fee_amount", "Source Fee Amount"),
            ("fee_currency", "Fee Currency"),
            ("net_tax_usd", "Net Tax USD"),
            ("economic_source", "Economic Source"),
            ("economic_warning", "Economic Warning"),
            ("source_usd", "Source USD"),
            ("implied_usd", "Implied USD"),
            ("value_variance_usd", "Variance USD"),
            ("value_tolerance_usd", "Tolerance USD"),
            ("input_reliability_status", "Input Reliability"),
            ("source_leg", "Source Leg"),
            ("source_notes", "Source Notes"),
            ('source_event_type', 'Original Source Event Type'),
        ]
        for column_index, (_field, label) in enumerate(columns, start=1):
            cell = sheet.cell(row=4, column=column_index, value=label)
            cell.font = Font(bold=True)

        for row_index, row in enumerate(get_import_economics_rows(self), start=5):
            for column_index, (field, _label) in enumerate(columns, start=1):
                value = row.get(field, "")
                if field == "date":
                    value = _excel_datetime(value)
                cell = sheet.cell(row=row_index, column=column_index, value=value)
                if field in {
                    "usd_spot", "gross_usd", "fee_usd", "net_tax_usd", "source_usd",
                    "implied_usd", "value_variance_usd", "value_tolerance_usd",
                }:
                    cell.number_format = '"$"#,##0.00_-'

        for column_index in range(1, len(columns) + 1):
            sheet.column_dimensions[get_column_letter(column_index)].width = 20
        sheet.column_dimensions["A"].width = 55
        sheet.column_dimensions["O"].width = 65
        sheet.column_dimensions["P"].width = 55

    def _write_calculation_suppression_sheet(self, workbook):
        sheet = workbook.create_sheet("Calculations Suppressed", 3)
        sheet["A1"] = "CALCULATIONS WITHHELD - SOURCE INPUTS NOT RELIABLE"
        sheet["A1"].font = Font(bold=True, size=16)
        sheet["A3"] = (
            "Gainz did not publish Sales, Gains, or Form 8949 calculation rows because at least "
            "one imported source row failed an input-integrity check. Correct or re-import the "
            "source data, then generate a new workbook."
        )
        sheet["A5"] = (
            "Diagnostic transaction and import-economics sheets remain available for review. "
            "No missing-basis disposition is presented as a $0-basis gain unless an exact "
            "professional resolution was explicitly applied to that transaction and quantity."
        )
        sheet.column_dimensions["A"].width = 120

    def export_to_excel(self, asset=None, date_range=None, by_year=True, output_dir=None, readiness=None):

        # Idea to programatically create Excel Links, Fancy ;-)
        # =HYPERLINK("[Export_Y2021-M03-D06_H19-M34.xlsx]Links!A20","Display Text")

        export_dir = output_dir or os.path.join(basedir, "exports")
        os.makedirs(export_dir, exist_ok=True)
        save_as_filename = os.path.join(export_dir, f"Export_{strftime('Y%Y-M%m-D%d_H%H-M%M')}.xlsx")

        # Template to use
        workbook = load_workbook(filename=_resource_file('Gainz_Export_Template-DO_NOT_MODIFY.xlsx'))
        self._write_export_status_sheet(workbook, readiness=readiness)
        self._write_cpa_resolution_sheet(workbook)
        self._write_import_economics_sheet(workbook)
        c_sheet = workbook['Conversions']
        l_sheet = workbook['Gains']
        a_sheet = workbook['All Transactions']
        s_sheet = workbook['Stats']
        t8949_sheet = workbook['8949']
        sales_sheet = workbook['Sales']


        input_reliability_failed = not (readiness or {}).get(
            "input_reliability",
            {"passed": True},
        ).get("passed", True)
        if input_reliability_failed:
            self._write_calculation_suppression_sheet(workbook)
        sales_rows = [] if input_reliability_failed else get_sales_report_rows(self)
        years = sorted({row["year"] for row in sales_rows})

        # Sales
        for year in years:
            print(f'exporting sales for {year}')

            ws = workbook.copy_worksheet(sales_sheet)
            ws.title = f'{year} Sales'

            row = 2
            for sale in sales_rows:
                if sale["year"] != year:
                    continue

                ws[f"A{row}"] = sale["description"]
                ws[f"B{row}"] = _excel_datetime(sale["date_acquired"])
                ws[f"C{row}"] = _excel_datetime(sale["date_sold"])
                ws[f"D{row}"] = sale["proceeds"]
                ws[f"D{row}"].number_format = '"$"#,##0.00_-'
                ws[f"E{row}"] = sale["cost_basis"]
                ws[f"E{row}"].number_format = '"$"#,##0.00_-'
                ws[f"F{row}"] = sale["gain_loss"]
                ws[f"F{row}"].number_format = '"$"#,##0.00_-'
                ws[f"G{row}"] = sale["source"]
                row += 1

        form_rows = [] if input_reliability_failed else get_form_8949_report_rows(self)
        form_years = sorted({row["year"] for row in form_rows})

        for term in ("short", "long"):
            term_label = term.capitalize()
            for year in form_years:
                ws = workbook.copy_worksheet(t8949_sheet)
                ws.title = f'{year} 8949 {term_label}'

                row = 2
                for form_row in form_rows:
                    if form_row["year"] != year or form_row["term"] != term:
                        continue

                    ws[f"A{row}"] = form_row["description"]
                    ws[f"B{row}"] = _excel_datetime(form_row["date_acquired"])
                    ws[f"C{row}"] = _excel_datetime(form_row["date_sold"])
                    ws[f"D{row}"] = form_row["proceeds"]
                    ws[f"D{row}"].number_format = '"$"#,##0.00_-'
                    ws[f"E{row}"] = form_row["cost_basis"]
                    ws[f"E{row}"].number_format = '"$"#,##0.00_-'
                    ws[f"H{row}"] = form_row["gain_loss"]
                    ws[f"H{row}"].number_format = '"$"#,##0.00_-'
                    ws[f"I{row}"] = form_row["source"]
                    row += 1

                if row == 2:
                    workbook.remove(ws)
                else:
                    row += 2
                    ws[f"C{row}"] = "Totals"
                    ws[f"D{row}"] = f"=SUM(D2:D{row -2})"
                    ws[f"D{row}"].number_format = '"$"#,##0.00_-'
                    ws[f"E{row}"] = f"=SUM(E2:E{row -2})"
                    ws[f"E{row}"].number_format = '"$"#,##0.00_-'
                    ws[f"H{row}"] = f"=SUM(H2:H{row -2})"
                    ws[f"H{row}"].number_format = '"$"#,##0.00_-'


        for asset in self.assets:

            # Conversions sheet
            sheetname = f'{asset} Conversions'
            conversions_sheet = workbook.copy_worksheet(c_sheet)
            conversions_sheet.title = sheetname

            column_names = []
            for cell in conversions_sheet[3]:
                column_names.append(cell.value)

            in_trans_type_index = column_names.index("In Transaction Type") + 1
            out_trans_type_index = column_names.index("Out Transaction Type") + 1
            symbol_index = column_names.index("Symbol") + 1
            time_stamp_index = column_names.index("Time Stamp") + 1
            quantity_index = column_names.index("Quantity") + 1
            usd_spot_index = column_names.index("USD Spot") + 1
            usd_total_index = column_names.index("USD Total") + 1
            reason_index = column_names.index("Reason") + 1

            row = 4
            for conversion in self.conversions:

                if conversion.symbol != asset:
                    continue

                conversions_sheet.cell(row=row, column=in_trans_type_index, value=conversion.input_trans_type)
                conversions_sheet.cell(row=row, column=out_trans_type_index, value=conversion.output_trans_type)
                conversions_sheet.cell(row=row, column=symbol_index, value=conversion.symbol)
                conversions_sheet.cell(row=row, column=time_stamp_index, value=_excel_datetime(conversion.time_stamp))
                conversions_sheet.cell(row=row, column=quantity_index, value=conversion.quantity)

                conversions_sheet.cell(row=row, column=usd_spot_index, value=conversion.usd_spot)
                conversions_sheet.cell(row=row, column=usd_spot_index).number_format = '"$"#,##0.00_-'

                conversions_sheet.cell(row=row, column=usd_total_index, value=conversion.usd_total)
                conversions_sheet.cell(row=row, column=usd_total_index).number_format = '"$"#,##0.00_-'

                conversions_sheet.cell(row=row, column=reason_index, value=conversion.reason)

                row += 1

            if row == 4:
                workbook.remove(conversions_sheet)


            # Gainz Sheet
            column_names = []
            for cell in l_sheet[1]:
                column_names.append(cell.value)

            sell_date_index = column_names.index("Sell Date") + 1
            sell_id_index = column_names.index("Sell ID") + 1
            sell_quantity_index = column_names.index("Sell Quantity") + 1
            sell_unlinked_index = column_names.index("Sell Unlinked") + 1
            sell_usd_total_index = column_names.index("Sell USD Total") + 1
            sell_usd_spot_index = column_names.index("Sell Spot USD") + 1
            sell_multi_link_index = column_names.index("Sell Multi-Link") + 1

            buy_link_usd_index = column_names.index("Link Buy in USD") + 1
            link_id_index = column_names.index("Link ID") + 1
            link_symbol_index = column_names.index("Link Asset") + 1
            link_quantity_index = column_names.index("Link Quantity") + 1
            link_profit_loss_index = column_names.index("Link Profit Loss") + 1
            sell_link_usd_index = column_names.index("Link Sell in USD") + 1
            date_acquired_index = column_names.index("Date Acquired") + 1

            buy_multi_link_index = column_names.index("Buy Multi-Link") + 1
            buy_date_index = column_names.index("Buy Date") + 1
            buy_id_index = column_names.index("Buy ID") + 1
            buy_quantity_index = column_names.index("Buy Quantity") + 1
            buy_unlinked_index = column_names.index("Buy Unlinked") + 1
            buy_usd_total_index = column_names.index("Buy USD Total") + 1
            buy_usd_spot_index = column_names.index("Buy Spot USD") + 1

            years = set()
            if not input_reliability_failed:
                for link in self.links:
                    if link.symbol != asset:
                        continue

                    years.add(link.sell.time_stamp.year)

            for year in years:

                sheetname = f'{year} {asset} Gains'
                links_sheet = workbook.copy_worksheet(l_sheet)
                links_sheet.title = sheetname

                row = 2
                profit_loss_total = 0.0
                for link in self.links:

                    if link.symbol != asset:
                        continue

                    if link.sell.time_stamp.year != year:
                        continue

                    if link.quantity <= 0.00000001:
                        continue

                    profit_loss_total += float(link.profit_loss)

                    links_sheet.cell(row=row, column=link_symbol_index, value=link.sell.symbol)
                    links_sheet.cell(row=row, column=link_id_index, value=link.id)
                    links_sheet.cell(row=row, column=buy_id_index, value=link.buy.id)
                    links_sheet.cell(row=row, column=sell_id_index, value=link.sell.id)
                    links_sheet.cell(row=row, column=buy_date_index, value=_excel_datetime(link.buy.time_stamp))
                    links_sheet.cell(row=row, column=buy_quantity_index, value=link.buy.quantity)
                    links_sheet.cell(row=row, column=buy_unlinked_index, value=link.buy.unlinked_quantity)

                    links_sheet.cell(row=row, column=buy_usd_spot_index, value=link.buy.usd_spot)
                    links_sheet.cell(row=row, column=buy_usd_spot_index).number_format = '"$"#,##0.00_-'

                    links_sheet.cell(row=row, column=buy_usd_total_index, value=link.buy.tax_usd_total)
                    links_sheet.cell(row=row, column=buy_usd_total_index).number_format = '"$"#,##0.00_-'

                    links_sheet.cell(row=row, column=buy_link_usd_index, value=link.link_buy_price)
                    links_sheet.cell(row=row, column=buy_link_usd_index).number_format = '"$"#,##0.00_-'

                    links_sheet.cell(row=row, column=link_quantity_index, value=link.quantity)

                    links_sheet.cell(row=row, column=link_profit_loss_index, value=link.profit_loss)
                    links_sheet.cell(row=row, column=link_profit_loss_index).number_format = '"$"#,##0.00_);[Red]("$"#,##0.00)'

                    links_sheet.cell(row=row, column=sell_link_usd_index, value=link.link_sell_price)
                    links_sheet.cell(row=row, column=sell_link_usd_index).number_format = '"$"#,##0.00_-'

                    links_sheet.cell(row=row, column=sell_date_index, value=_excel_datetime(link.sell.time_stamp))
                    links_sheet.cell(row=row, column=sell_quantity_index, value=link.sell.quantity)
                    links_sheet.cell(row=row, column=sell_unlinked_index, value=link.sell.unlinked_quantity)

                    links_sheet.cell(row=row, column=sell_usd_spot_index, value=link.sell.usd_spot)
                    links_sheet.cell(row=row, column=sell_usd_spot_index).number_format = '"$"#,##0.00_-'

                    links_sheet.cell(row=row, column=sell_usd_total_index, value=link.sell.tax_usd_total)
                    links_sheet.cell(row=row, column=sell_usd_total_index).number_format = '"$"#,##0.00_-'

                    links_sheet.cell(row=row, column=sell_multi_link_index, value=link.sell.multi_link)
                    links_sheet.cell(row=row, column=buy_multi_link_index, value=link.buy.multi_link)

                    row += 1

                row += 2

                links_sheet.cell(row=row, column=link_profit_loss_index, value="Profit/Loss Total: ${:,.2f}".format(profit_loss_total))

                if row == 4:
                    workbook.remove(links_sheet)

            # All Transactions sheet
            sheetname = f'{asset} Transactions'
            all_trans_sheet = workbook.copy_worksheet(a_sheet)
            all_trans_sheet.title = sheetname

            column_names = []
            for cell in all_trans_sheet[1]:
                column_names.append(cell.value)

            id_index = column_names.index("Transaction ID") + 1
            symbol_index = column_names.index("Symbol") + 1
            trans_type_index = column_names.index("Transaction Type") + 1
            time_stamp_index = column_names.index("Time Stamp") + 1
            quantity_index = column_names.index("Quantity") + 1
            links_index = column_names.index("Links") + 1
            unlinked_index = column_names.index("Unlinked") + 1
            usd_spot_index = column_names.index("USD Spot") + 1
            usd_total_index = column_names.index("USD Total") + 1
            source_index = column_names.index("Source") + 1

            row = 2
            for trans in self.transactions:

                if trans.symbol != asset:
                    continue

                all_trans_sheet.cell(row=row, column=id_index, value=trans.id)
                all_trans_sheet.cell(row=row, column=symbol_index, value=trans.symbol)
                all_trans_sheet.cell(row=row, column=trans_type_index, value=trans.trans_type)
                all_trans_sheet.cell(row=row, column=time_stamp_index, value=_excel_datetime(trans.time_stamp))
                all_trans_sheet.cell(row=row, column=quantity_index, value=trans.quantity)
                all_trans_sheet.cell(row=row, column=unlinked_index, value=trans.unlinked_quantity)

                all_trans_sheet.cell(row=row, column=usd_spot_index, value=trans.usd_spot)
                all_trans_sheet.cell(row=row, column=usd_spot_index).number_format = '"$"#,##0.00_-'

                all_trans_sheet.cell(row=row, column=usd_total_index, value=trans.tax_usd_total)
                all_trans_sheet.cell(row=row, column=usd_total_index).number_format = '"$"#,##0.00_-'

                all_trans_sheet.cell(row=row, column=source_index, value=trans.source)

                if len(trans.links) > 0:
                    all_trans_sheet.cell(row=row, column=links_index, value=str(trans.links))

                row += 1

            if row == 2:
                workbook.remove(all_trans_sheet)


            # Links Sheet
            sheetname = f'{asset} Stats'
            asset_stats_sheet = workbook.copy_worksheet(s_sheet)
            asset_stats_sheet.title = sheetname


            date_range = {
                'start_date': '',
                'end_date': ''
            }

            date_range = get_transactions_date_range(self, date_range)

            # get stats table data
            stats_table_data = get_stats_table_data_range(self, date_range)

            # get stats for selected asset
            asset_stats = None
            for a in stats_table_data:
                if a['symbol'] == asset:
                    asset_stats = a
                    break


            # print(asset_stats)

            # Create detailed stats table data
            detailed_stats = [
                ["Quantity Purchased", asset_stats['total_purchased_quantity']],
                ["Number of Buys", asset_stats["num_buys"]],
                ["Number of Sells", asset_stats["num_sells"]],
                ["Number of Links", asset_stats["num_links"]],
                ["Average Buy Price", asset_stats["average_buy_price"]],
                ["Average Sell Price", asset_stats["average_sell_price"]],
                ["Quantity Sold", asset_stats['total_sold_quantity']],
                ["Quantity Sold Unlinked", asset_stats['total_sold_unlinked_quantity']],
                ["Quantity Purchased Unlinked", asset_stats['total_purchased_unlinked_quantity']],
                ["Quantity Purchased in USD", asset_stats['total_purchased_usd']],
                ["Quantity Sold in USD", asset_stats['total_sold_usd']],
                ["Profit / Loss in USD* (Valid when Quantity Sold Unlinked is 0)", asset_stats['profit_loss_total']],
            ]

            row = 2
            for i in detailed_stats:
                asset_stats_sheet.cell(row=row, column=1, value=i[0])
                asset_stats_sheet.cell(row=row, column=1).number_format = '"$"#,##0.00_-'
                asset_stats_sheet.cell(row=row, column=2, value=i[1])
                asset_stats_sheet.cell(row=row, column=2).number_format = '"$"#,##0.00_-'

                row += 1


        workbook.remove(a_sheet)
        workbook.remove(c_sheet)
        workbook.remove(l_sheet)
        workbook.remove(s_sheet)
        workbook.remove(t8949_sheet)
        workbook.remove(sales_sheet)


        workbook.save(save_as_filename)
        print(f"Saving to {save_as_filename}")

        return save_as_filename

    def _reduce_transaction_quantity(self, trans, quantity):
        remaining = round_decimals_down(trans.quantity - quantity, decimals=9)
        if remaining <= 0.000000001:
            self.transactions.remove(trans)
            return

        trans.quantity = remaining
        trans.name = f"{trans.time_stamp} {trans.quantity}"

    def _record_conversion(self, trans, quantity, output_trans_type, reason):
        conversion = Conversion(
            input_trans_type=trans.trans_type,
            output_trans_type=output_trans_type,
            input_symbol=trans.symbol,
            input_quantity=quantity,
            input_time_stamp=trans.time_stamp,
            input_usd_spot=trans.usd_spot,
            input_usd_total=quantity * trans.usd_spot,
            reason=reason,
            source=f"{trans.source} Reclassified in Gainz App",
        )
        self.conversions.append(conversion)

    def convert_send_to_sell(
        self,
        send_uid,
        proceeds_value,
        event_classification,
        evidence_reference,
    ):
        send = next(
            (
                trans
                for trans in self.transactions
                if trans.uid == str(send_uid) and trans.trans_type == "send"
            ),
            None,
        )
        if send is None:
            raise ValueError("The selected send could not be found. Refresh the review and select it again.")

        proceeds_value = float(proceeds_value)
        if not math.isfinite(proceeds_value) or proceeds_value < 0:
            raise ValueError("Enter supported proceeds or amount realized of $0 or more.")

        evidence_reference = str(evidence_reference or "").strip()
        if not evidence_reference:
            raise ValueError("Cite the source record, valuation source, or CPA workpaper.")

        proceeds_spot = proceeds_value / send.quantity
        sell = Sell(
            symbol=send.symbol,
            quantity=send.quantity,
            time_stamp=send.time_stamp,
            usd_spot=proceeds_spot,
            source=f"Gainz professional documented disposition from {send.source}",
        )
        reason = (
            f"Professional direction recorded by user: {event_classification}; proceeds ${proceeds_value:.2f}; "
            f"evidence {evidence_reference}"
        )

        self.transactions.append(sell)
        self._record_conversion(send, send.quantity, "sell", reason)
        self.transactions.remove(send)

        return sell

    def apply_cpa_basis_resolution(
        self,
        target_sell_uid,
        quantity,
        acquisition_date,
        basis_value,
        proceeds_value,
        basis_method,
        evidence_reference,
        work_order_item_id,
        acquisition_date_method="documented_date",
    ):
        sell = next(
            (
                trans
                for trans in self.transactions
                if trans.uid == str(target_sell_uid) and trans.trans_type == "sell"
            ),
            None,
        )
        if sell is None:
            raise ValueError("The sale under review could not be found. Refresh the review queue.")

        quantity = float(quantity)
        if (
            not math.isfinite(quantity)
            or quantity <= 0
            or abs(quantity - sell.unlinked_quantity) > 0.000000009
        ):
            raise ValueError("The basis quantity must match the unresolved quantity on the selected sale.")

        sell_at = sell.time_stamp
        if getattr(sell_at, "tzinfo", None):
            sell_at = sell_at.replace(tzinfo=None)

        acquisition_date_method = str(acquisition_date_method or "documented_date").strip()
        if acquisition_date_method == "cpa_conservative_short_term":
            acquired_at = sell_at
        else:
            if acquisition_date_method != "documented_date":
                raise ValueError("Choose a supported acquisition-date method.")
            if isinstance(acquisition_date, datetime.datetime):
                acquired_at = acquisition_date
            elif isinstance(acquisition_date, datetime.date):
                acquired_at = datetime.datetime.combine(acquisition_date, datetime.time.min)
            else:
                try:
                    acquired_at = datetime.datetime.fromisoformat(str(acquisition_date or "").strip())
                except ValueError as exc:
                    raise ValueError("Enter the supported acquisition date.") from exc

            if getattr(acquired_at, "tzinfo", None):
                acquired_at = acquired_at.replace(tzinfo=None)
            if acquired_at > sell_at:
                raise ValueError("The acquisition date cannot be after the disposition date.")

        basis_value = float(basis_value)
        proceeds_value = float(proceeds_value)
        if not math.isfinite(basis_value):
            raise ValueError("Enter a finite adjusted basis in U.S. dollars.")
        if basis_value < 0:
            raise ValueError("Adjusted basis cannot be negative.")
        if acquisition_date_method == "cpa_conservative_short_term" and abs(basis_value) > 0.000000001:
            raise ValueError("The conservative short-term assumption requires $0 adjusted basis.")
        if not math.isfinite(proceeds_value):
            raise ValueError("Enter finite supported proceeds or amount realized.")
        if proceeds_value < 0:
            raise ValueError("Supported proceeds or amount realized must be $0 or more.")

        evidence_reference = str(evidence_reference or "").strip()
        if not evidence_reference:
            raise ValueError("Cite the source record or CPA workpaper supporting this resolution.")

        adjustment_buy = Buy(
            symbol=sell.symbol,
            quantity=quantity,
            time_stamp=acquired_at,
            usd_spot=basis_value / quantity,
            source=f"Gainz professional basis adjustment {work_order_item_id}",
        )
        self.transactions.append(adjustment_buy)
        link = sell.link_transaction(adjustment_buy, quantity)
        link.proceeds_override = proceeds_value
        link.cost_basis_override = basis_value
        link.resolution_item_id = str(work_order_item_id or "")
        link.refresh_prices()

        self._record_conversion(
            adjustment_buy,
            quantity,
            "basis_adjustment",
            (
                f"Professional basis resolution recorded by user ({basis_method}); evidence {evidence_reference}; "
                f"acquisition-date method {acquisition_date_method}; work order {work_order_item_id}"
            ),
        )
        return adjustment_buy, link

    def convert_buys_to_lost(self, asset, amount):
        amount_remaining = max(float(amount), 0.0)
        converted_quantity = 0.0
        converted_count = 0

        buys = [
            trans for trans in self.transactions
            if trans.symbol == asset and trans.trans_type == 'buy' and trans.unlinked_quantity > 0.000000001
        ]
        buys.sort(key=lambda x: x.time_stamp, reverse=True)

        for buy in buys:
            if amount_remaining <= 0.000000001:
                break

            quantity = min(buy.unlinked_quantity, amount_remaining)
            self._record_conversion(buy, quantity, 'lost', 'Marked documented buy lot for loss review')
            self._reduce_transaction_quantity(buy, quantity)

            amount_remaining -= quantity
            converted_quantity += quantity
            converted_count += 1

        return f"Marked {converted_quantity} {asset} from {converted_count} buy transaction(s) for loss review."

    def convert_receives_to_buys(self, asset, amount_to_convert):
        amount_remaining = max(float(amount_to_convert), 0.0)
        converted_quantity = 0.0
        converted_count = 0

        receives = [
            trans for trans in self.transactions
            if trans.symbol == asset and trans.trans_type == 'receive' and trans.unlinked_quantity > 0.000000001
        ]
        receives.sort(key=lambda x: x.time_stamp)

        for receive in receives:
            if amount_remaining <= 0.000000001:
                break

            quantity = min(receive.unlinked_quantity, amount_remaining)
            buy = Buy(
                symbol=receive.symbol,
                quantity=quantity,
                time_stamp=receive.time_stamp,
                usd_spot=receive.usd_spot,
                source="Gainz App documented receive buy",
            )

            self.transactions.append(buy)
            self._record_conversion(receive, quantity, 'buy', 'Reclassified documented receive as buy')
            self._reduce_transaction_quantity(receive, quantity)

            amount_remaining -= quantity
            converted_quantity += quantity
            converted_count += 1

        return f"Reclassified {converted_quantity} {asset} from {converted_count} receive transaction(s) as buy transaction(s) for review."


    def delete(self, filename):
        os.rename(filename, f"{filename}.bak")

    def first_transaction_date(self, asset=None):
        """
        Returns a dictionary with the first transaction date for each asset or a specific asset.

        Args:
            asset (str, optional): The symbol of the asset to get the first transaction date for.
                                   If None, returns dates for all assets. Defaults to None.

        Returns:
            dict: A dictionary with asset symbols as keys and their first transaction dates as values.
        """
        all_trans = {}

        for trans in self.transactions:
            # If asset is provided skip others
            if asset is not None:
                if trans.symbol != asset:
                    continue

            # Create key val for symbol
            if trans.symbol not in all_trans.keys():
                all_trans[trans.symbol] = []

            all_trans[trans.symbol].append(trans)

        # Sort By Time Stamp
        for key in all_trans.keys():
            all_trans[key].sort(key=lambda x: x.time_stamp.replace(tzinfo=None))        # Extract first transaction Date
        first_time_stamps = {}
        for key in all_trans.keys():
            first_time_stamps[key] = all_trans[key][0].time_stamp.replace(tzinfo=None)

        return first_time_stamps

    def last_transaction_date(self, asset=None):
        """
        Returns a dictionary with the last transaction date for each asset or a specific asset.

        Args:
            asset (str, optional): The symbol of the asset to get the last transaction date for.
                                  If None, returns dates for all assets. Defaults to None.

        Returns:
            dict: A dictionary with asset symbols as keys and their last transaction dates as values.
        """
        all_trans = {}

        for trans in self.transactions:
            # If asset is provided skip others
            if asset is not None:
                if trans.symbol != asset:
                    continue

            # Create key val for symbol
            if trans.symbol not in all_trans.keys():
                all_trans[trans.symbol] = []

            all_trans[trans.symbol].append(trans)

        # Sort By Time Stamp
        for key in all_trans.keys():
            all_trans[key].sort(key=lambda x: x.time_stamp.replace(tzinfo=None))

        # Extract last transaction Date
        last_time_stamps = {}
        for key in all_trans.keys():
            if all_trans[key]:  # Check if the list is not empty
                last_time_stamps[key] = all_trans[key][-1].time_stamp.replace(tzinfo=None)

        return last_time_stamps

    def auto_link(self, asset=None, algo='fifo', date_range=None, min_unlinked=0.000001, year=None):
        """
        Automatically links buy and sell transactions based on specified algorithm.

        Args:
            asset (str, optional): The asset to link. If None, link all assets.
            algo (str, optional): The algorithm to use ('fifo' or 'filo'). Defaults to 'fifo'.
            date_range (dict, optional): Date range to filter transactions by.
            min_unlinked (float, optional): Minimum unlinked quantity to consider. Defaults to 0.000001.
            year (int, optional): Tax year to filter sells by. Ignored when date_range is provided.

        Returns:
            list: List of failures where sells couldn't be fully linked.
        """
        from date_parsing import parse_gainz_datetime

        buys = {}
        sells = {}
        failures = []

        if isinstance(year, str):
            year = year.strip()
            if year in ("", "All Time"):
                year = None

        if year is not None and date_range is None:
            date_range = {
                'start_date': f"01/01/{year} 12:00 AM",
                'end_date': f"12/31/{year} 11:59 PM",
            }

        # Get buys and sells by asset
        for trans in self.transactions:
            if asset is not None and trans.symbol != asset:
                continue

            if trans.symbol not in buys:
                buys[trans.symbol] = []
                sells[trans.symbol] = []

            if trans.trans_type == 'buy':
                buys[trans.symbol].append(trans)
            elif trans.trans_type == 'sell':
                sells[trans.symbol].append(trans)

        # Filter by date range if provided
        if date_range is not None:
            try:
                start_date = parse_gainz_datetime(date_range['start_date'])
                end_date = parse_gainz_datetime(date_range['end_date'])

                # Filter Transactions to date range
                for key in sells.keys():
                    filtered_transactions = []
                    for trans in sells[key]:
                        if isinstance(trans.time_stamp, str):
                            trans_time_stamp = parse_gainz_datetime(trans.time_stamp)
                        else:
                            trans_time_stamp = trans.time_stamp

                        # Make all timestamps timezone-naive for comparison
                        if hasattr(trans_time_stamp, 'tzinfo') and trans_time_stamp.tzinfo:
                            trans_time_stamp = trans_time_stamp.replace(tzinfo=None)
                        if hasattr(start_date, 'tzinfo') and start_date.tzinfo:
                            start_date = start_date.replace(tzinfo=None)
                        if hasattr(end_date, 'tzinfo') and end_date.tzinfo:
                            end_date = end_date.replace(tzinfo=None)

                        if trans_time_stamp >= start_date and trans_time_stamp <= end_date:
                            filtered_transactions.append(trans)

                    sells[key] = filtered_transactions

            except Exception as e:
                print(f"Error filtering by year: {e}")

        # sort for algo types
        if algo == 'fifo':
            # sort buys and sells by time_stamp
            for key in buys.keys():
                buys[key].sort(key=lambda x: x.time_stamp.replace(tzinfo=None) if hasattr(x.time_stamp, 'replace') else x.time_stamp)

            for key in sells.keys():
                sells[key].sort(key=lambda x: x.time_stamp.replace(tzinfo=None) if hasattr(x.time_stamp, 'replace') else x.time_stamp)

            from utils import round_decimals_down

            keys = list(sells.keys())
            keys.sort()
            for key in keys:
                quantity_linked = 0.0
                links = []

                # loop sells to find link candidate
                for sell in sells[key]:
                    # check if sell has remaining unlinked quantity
                    if sell.unlinked_quantity > min_unlinked:

                        #loop buys to find link candidate
                        for buy in buys[key]:
                            link_quantity = None

                            # break if sell has no remaining unlinked quantity
                            if sell.unlinked_quantity <= min_unlinked:
                                break

                            # Skip if buy has no remaining unlinked quantity
                            if buy.unlinked_quantity <= min_unlinked:
                                continue

                            # check if buy came before sell
                            buy_time = buy.time_stamp.replace(tzinfo=None) if hasattr(buy.time_stamp, 'replace') else buy.time_stamp
                            sell_time = sell.time_stamp.replace(tzinfo=None) if hasattr(sell.time_stamp, 'replace') else sell.time_stamp

                            if buy_time >= sell_time:
                                continue

                            # Link
                            # if sell unlinked is greater than buy unlinked, link quantity equals buy unlinked
                            if sell.unlinked_quantity >= buy.unlinked_quantity:
                                link_quantity = buy.unlinked_quantity

                            # if sell unlinked is less than buy unlinked, link quantity equals sell unlinked
                            elif sell.unlinked_quantity <= buy.unlinked_quantity:
                                link_quantity = sell.unlinked_quantity

                            # Set max length of link
                            link_quantity = round_decimals_down(link_quantity)

                            # Determine link profitability
                            buy_price = link_quantity * buy.usd_spot
                            sell_price = link_quantity * sell.usd_spot
                            profit = sell_price - buy_price

                            # if the link is less than $1.00 skip it
                            if abs(profit) < 1.0:
                                continue

                            link = sell.link_transaction(buy, link_quantity)
                            links.append(link)
                            quantity_linked += link.quantity

                        if (sell.unlinked_quantity * sell.usd_spot) > min_unlinked:
                            failures.append({
                                'asset': sell.symbol,
                                'unlinkable': sell.unlinked_quantity,
                                'quantity': sell.quantity,
                                'timestamp': sell.time_stamp,
                                'algo': algo
                            })

        elif algo == 'filo':
            for key in buys.keys():
                buys[key].sort(key=lambda x: x.time_stamp, reverse=True)

            for key in sells.keys():
                sells[key].sort(key=lambda x: x.time_stamp.replace(tzinfo=None) if hasattr(x.time_stamp, 'replace') else x.time_stamp)

            from utils import round_decimals_down

            keys = list(sells.keys())
            keys.sort()

            for key in keys:
                quantity_linked = 0.0
                links = []

                for sell in sells[key]:
                    # check if sell has remaining unlinked quantity
                    if sell.unlinked_quantity > min_unlinked:
                        for buy in buys[key]:
                            link_quantity = None

                            # break if sell has no remaining unlinked quantity
                            if sell.unlinked_quantity <= min_unlinked:
                                break

                            # Skip if buy has no remaining unlinked quantity
                            if buy.unlinked_quantity <= min_unlinked:
                                continue

                            # check if buy came before sell
                            buy_time = buy.time_stamp.replace(tzinfo=None) if hasattr(buy.time_stamp, 'replace') else buy.time_stamp
                            sell_time = sell.time_stamp.replace(tzinfo=None) if hasattr(sell.time_stamp, 'replace') else sell.time_stamp

                            if buy_time >= sell_time:
                                continue

                            # Link
                            # if sell unlinked is greater than buy unlinked, link quantity equals buy unlinked
                            if sell.unlinked_quantity >= buy.unlinked_quantity:
                                link_quantity = buy.unlinked_quantity

                            # if sell unlinked is less than buy unlinked, link quantity equals sell unlinked
                            elif sell.unlinked_quantity <= buy.unlinked_quantity:
                                link_quantity = sell.unlinked_quantity

                            # Set max length of link
                            link_quantity = round_decimals_down(link_quantity)

                            # Determine link profitability
                            buy_price = link_quantity * buy.usd_spot
                            sell_price = link_quantity * sell.usd_spot
                            profit = sell_price - buy_price

                            # if the link is less than 1 dollar skip it
                            if abs(profit) < 1.0:
                                continue

                            link = sell.link_transaction(buy, link_quantity)
                            links.append(link)
                            quantity_linked += link.quantity

                        if (sell.unlinked_quantity * sell.usd_spot) > min_unlinked:
                            failures.append({
                                'asset': sell.symbol,
                                'unlinkable': sell.unlinked_quantity,
                                'quantity': sell.quantity,
                                'timestamp': sell.time_stamp,
                                'algo': algo
                            })

        elif algo in ('min_gain', 'min_gain_long'):
            for key in buys.keys():
                buys[key].sort(key=lambda x: x.usd_spot, reverse=True)

            for key in sells.keys():
                sells[key].sort(key=lambda x: x.time_stamp.replace(tzinfo=None) if hasattr(x.time_stamp, 'replace') else x.time_stamp)

            from utils import round_decimals_down

            keys = list(sells.keys())
            keys.sort()

            for key in keys:
                for sell in sells[key]:
                    if sell.unlinked_quantity > min_unlinked:
                        for buy in buys[key]:
                            link_quantity = None

                            if sell.unlinked_quantity <= min_unlinked:
                                break

                            if buy.unlinked_quantity <= min_unlinked:
                                continue

                            buy_time = buy.time_stamp.replace(tzinfo=None) if hasattr(buy.time_stamp, 'replace') else buy.time_stamp
                            sell_time = sell.time_stamp.replace(tzinfo=None) if hasattr(sell.time_stamp, 'replace') else sell.time_stamp

                            if buy_time >= sell_time:
                                continue

                            if algo == 'min_gain_long' and (sell_time - buy_time).days <= 365:
                                continue

                            if sell.unlinked_quantity >= buy.unlinked_quantity:
                                link_quantity = buy.unlinked_quantity
                            elif sell.unlinked_quantity <= buy.unlinked_quantity:
                                link_quantity = sell.unlinked_quantity

                            link_quantity = round_decimals_down(link_quantity)

                            buy_price = link_quantity * buy.usd_spot
                            sell_price = link_quantity * sell.usd_spot
                            profit = sell_price - buy_price

                            if abs(profit) < 1.0:
                                continue

                            sell.link_transaction(buy, link_quantity)

                        if (sell.unlinked_quantity * sell.usd_spot) > min_unlinked:
                            failures.append({
                                'asset': sell.symbol,
                                'unlinkable': sell.unlinked_quantity,
                                'quantity': sell.quantity,
                                'timestamp': sell.time_stamp,
                                'algo': algo
                            })

        # Update transactions after linking
        for trans in self.transactions:
            trans.update_linked_transactions()
            trans.set_multi_link()

        return failures

if __name__ == "__main__":
    transactions = Transactions()
    asset = "BTC"
    buys = [trans for trans in transactions if trans.symbol == asset and trans.trans_type == "buy"]
    sells = [trans for trans in transactions if trans.symbol == asset and trans.trans_type == "sell"]
    sends = [trans for trans in transactions if trans.symbol == asset and trans.trans_type == "send"]
    receives = [trans for trans in transactions if trans.symbol == asset and trans.trans_type == "receive"]

    buys.sort(key=lambda x: x.time_stamp)
    sends.sort(key=lambda x: x.time_stamp)
    receives.sort(key=lambda x: x.time_stamp)

    sent_quantity = 0.0
    received_quantity = 0.0
    bought_quantity = 0.0
    sold_quantity = 0.0
    sold_unlinked = 0.0
    bought_unlinked = 0.0

    for r in receives:
        received_quantity += r.quantity

    for send in sends:
        sent_quantity += send.quantity

    for b in buys:
        bought_quantity += b.quantity
        bought_unlinked += b.unlinked_quantity

    for s in sells:
        sold_quantity += s.quantity
        sold_unlinked += s.unlinked_quantity

    print(f"\n bought {bought_quantity} \n sent {sent_quantity} \n received {received_quantity} \n sold {sold_quantity} \n sold unlinked {sold_unlinked} \n bought unlinked {bought_unlinked}")

    transactions.auto_link(asset=None, algo='fifo')

    buys = [trans for trans in transactions if trans.symbol == asset and trans.trans_type == "buy"]
    sells = [trans for trans in transactions if trans.symbol == asset and trans.trans_type == "sell"]
    sends = [trans for trans in transactions if trans.symbol == asset and trans.trans_type == "send"]
    receives = [trans for trans in transactions if trans.symbol == asset and trans.trans_type == "receive"]

    buys.sort(key=lambda x: x.time_stamp)
    sends.sort(key=lambda x: x.time_stamp)
    receives.sort(key=lambda x: x.time_stamp)

    sent_quantity = 0.0
    received_quantity = 0.0
    bought_quantity = 0.0
    sold_quantity = 0.0
    sold_unlinked = 0.0
    bought_unlinked = 0.0

    for r in receives:
        received_quantity += r.quantity

    for send in sends:
        sent_quantity += send.quantity

    for b in buys:
        bought_quantity += b.quantity
        bought_unlinked += b.unlinked_quantity

    for s in sells:
        sold_quantity += s.quantity
        sold_unlinked += s.unlinked_quantity

    print(f"\n bought {bought_quantity} \n sent {sent_quantity} \n received {received_quantity} \n sold {sold_quantity} \n sold unlinked {sold_unlinked} \n bought unlinked {bought_unlinked}")

    filename = transactions.save()
    transactions.load(filename=filename)

    buys = [trans for trans in transactions if trans.symbol == asset and trans.trans_type == "buy"]
    sells = [trans for trans in transactions if trans.symbol == asset and trans.trans_type == "sell"]
    sends = [trans for trans in transactions if trans.symbol == asset and trans.trans_type == "send"]
    receives = [trans for trans in transactions if trans.symbol == asset and trans.trans_type == "receive"]

    buys.sort(key=lambda x: x.time_stamp)
    sends.sort(key=lambda x: x.time_stamp)
    receives.sort(key=lambda x: x.time_stamp)

    sent_quantity = 0.0
    received_quantity = 0.0
    bought_quantity = 0.0
    sold_quantity = 0.0
    sold_unlinked = 0.0
    bought_unlinked = 0.0

    for r in receives:
        received_quantity += r.quantity

    for send in sends:
        sent_quantity += send.quantity

    for b in buys:
        bought_quantity += b.quantity
        bought_unlinked += b.unlinked_quantity

    for s in sells:
        sold_quantity += s.quantity
        sold_unlinked += s.unlinked_quantity
        print(f"\n\n bought {bought_quantity} \n sent {sent_quantity} \n received {received_quantity} \n sold {sold_quantity} \n sold unlinked {sold_unlinked} \n bought unlinked {bought_unlinked}")

@lru_cache(maxsize=1024)
def calculate_gain(sell, buy):
    return sell.usd_spot * sell.quantity - buy.usd_spot * buy.quantity













