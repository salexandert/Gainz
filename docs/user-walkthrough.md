# Using Gainz From Import To Audit Packet

This walkthrough shows the intended end-to-end Gainz workflow. Use the demo CSVs first if you are learning the product, then repeat the same process with your real exchange exports.

Gainz runs locally. Imported files, generated saves, exports, and audit packets stay on your computer unless you choose to share them.

If cost basis is new to you, start with the [crypto cost basis learning path]({{ '/guides/crypto-cost-basis-learning/' | relative_url }}), then return here for the click-by-click Gainz flow.

## 1. Start Gainz

Download the latest package from the [Gainz download page]({{ '/download/' | relative_url }}), then:

1. Unzip `Gainz-Windows.zip` and double-click `Gainz.exe` on Windows, or unzip `Gainz-macOS.zip` and open `Gainz.app` on macOS.
2. Keep the launcher window open while using Gainz.
3. Click **Open Gainz** in the launcher window.

The launcher opens a small desktop window with the local web address, usually:

```text
http://127.0.0.1:5000/
```

On first run, Gainz asks you to create a local admin account in the browser. The password is hashed into the local database and is not written to a plaintext credentials file.

If you forget the local password, use **Reset Password** in the launcher. Gainz returns to the first-run account setup screen and asks you to choose new local credentials; no temporary password is created. The local password gates the browser UI but does not encrypt imported CSVs, XLSX saves, exports, or audit packets. See [Reset Your Local Gainz Login]({{ '/guides/local-password-reset/' | relative_url }}).

## 2. Use Guided Reconciliation

After sign-in, start on **Dashboard**. This opens the **Guided Reconciliation** flow.

The guided interview uses six numbered stages. The progress line stays visible as you move between questions:

- **1 Source Files**: load exchange CSVs or synthetic demo data, then review input correctness and source coverage.
- **2 Current Holdings**: enter dated, supported balances or document that a balance is unknown.
- **3 Resolve Gaps**: review one missing-basis, holdings, or transfer question at a time.
- **4 Tax Evidence**: review filing evidence and confirmed totals separately for each year.
- **5 Results**: review calculation limits and optionally estimate current holdings value.
- **6 Export**: choose output, inspect the preview, acknowledge draft limits when required, and generate the packet.

Gainz opens the stage that needs your attention now. You can click a lower stage to review what already happened. Future stages open as previews only and point you back to the current task until earlier work is ready. **Next step** stays locked when Gainz still needs the current stage completed.

Each question identifies the decision and next action. Detailed tables and source controls remain available in Expert mode. Unknown history can continue through the research path without being presented as resolved or filing-ready.

Guided pages also include a **Current task / Why / Best next action** band. Read this first when you land on a page; it tells you what Gainz is asking you to decide before showing source details or advanced tools.

Before generating a packet, expand **CPA handoff brief** to see year-specific calculation limits and open records requests. The packet includes the same brief as `CPA_REVIEW_BRIEF.md` and `03_manifests/cpa_review_brief.json`. Original transaction files that are unavailable stay listed in preview and the manifest and keep the output draft-only. Reference-only evidence is not copied; arrange separate secure delivery of any documents your professional needs.

## 3. Import Transaction Files

From **Guided Reconciliation**, click **Open import**. Gainz opens **Step 1: Import Data**.

The Import page is intentionally staged:

- Primary actions: **Try Demo Data** and **Choose CSV file**. Drag/drop still works, but the visible file picker is the normal path.
- Secondary actions: **Column review options**, which stay collapsed unless Gainz cannot confidently map the file or you choose to review headers first.
- Tertiary review: **Add manual rows**, **Show current import status**, and **Review data sources and revisions** stay collapsed until needed.

If you are learning Gainz, click **Try Demo Data**. This loads the bundled synthetic Cash App, Coinbase, and Coinbase Convert files so you can reach Reconcile and Reports & Export without using private records.

Upload one file at a time. After a file is selected, Gainz shows the filename, import progress, and how many rows were imported, skipped, or warned after each upload.

For Coinbase's current official raw export, Gainz pauses before changing the save. Review the source-row count, resulting acquired/disposed legs, quantity totals by asset and type, source-reported proceeds and basis, warnings, and source rows that will remain unimported. Ledger Live operations exports use the same required confirmation preview for IN/OUT wallet movements and crypto-denominated fees. Confirm only when the preview matches the source.

Gainz commits the exact normalized rows shown in these native previews. It verifies the source file hash and expected result count at confirmation. If the commit cannot reproduce the preview, Gainz restores the prior data and shows one source-level failure instead of leaving partial transactions, hundreds of row warnings, or a misleading save revision.

After each import, complete **Step 1.3: Confirm Imported Values**. Compare the source row, quantity, gross value, fee, fee currency, and total cost or net proceeds. Gainz keeps economic warnings blocking when a crypto-denominated fee cannot be valued or when source gross, fee, and net values do not reconcile.

If Gainz reports **Inputs not reliable**, stop there. A source quantity, unit price, and USD total materially disagree. Gainz suppresses Form 8949, year-level calculated comparisons, and all populated Gains/Sales sheets until you inspect the named source row and correct or re-import it. The workbook contains a `Calculations Suppressed` explanation instead. Open **Show import row receipt** to see the source hash, row number, transaction ID, original quantity, interpreted quantity, outcome, and exact reason for every imported or skipped row.

After the imported economics look correct and source warnings have a decision, use **Step 1.4: Continue to Declare Holdings**.

Supported workflows currently include:

- Cash App CSV exports
- Coinbase CSV exports
- Coinbase official raw dual-leg exports
- Coinbase Convert rows
- Coinbase Pro / GDAX fills
- Ledger Live operations exports
- Kraken and other custom CSVs through Advanced Import / Column Mapping
- Batch manual transaction entry

See the [importer coverage and economic-fields matrix]({{ '/importer-coverage/' | relative_url }}) for the exact native and mapped fields, fee behavior, and current limitations.

File names help Gainz detect native formats. Use names that include terms such as `cash_app`, `coinbase`, `coinbase_pro`, or `gdax`. Kraken and other formats should use Advanced Import / Column Mapping so you can confirm the header and economic fields explicitly.

Gainz also recognizes common column-name variations. For example, headers like `Transaction Date`, `Activity Type`, `Crypto Quantity`, `Token Symbol`, `Spot Price USD`, and `Transaction Value` can be mapped into the import fields even when an exchange changes its export wording. If the columns are too unusual, Gainz asks for the header row and lets you choose the Date/time, Transaction type, Asset symbol, Asset quantity, and USD price/value columns.

If Gainz reports import warnings, review the warning table before relying on generated reports. If Gainz flags **Possible overlapping source files**, open **Review data sources and revisions**. Gainz flags pairs that look like a full-history export plus a year-specific export, or files with overlapping transaction signatures. If one source duplicates another, remove only the duplicate or overlapping source from current data and keep the original CSV for evidence.

![Gainz Import page]({{ '/assets/screenshots/gainz-import-manage-data.png' | relative_url }})
{: .screenshot-frame }

## 4. Add Source-Backed Manual Rows When Needed

If a CSV is missing known buys or sells, open **Add manual rows** on the Import page.

Enter as many rows as needed, leave unused rows blank, and submit the batch. Gainz saves the batch as one revision with source `Gainz App Manual Add`.

![Gainz manual transaction batch entry table]({{ '/assets/screenshots/gainz-manual-batch-entry.png' | relative_url }})
{: .screenshot-frame }

For a safe test run, upload:

```text
demo_data/cash_app_sample.csv
demo_data/coinbase_sample.csv
demo_data/coinbase_convert_sample.csv
```

## 5. Follow Next Action And Declare Holdings

Return to **Dashboard** after importing and follow the highlighted current stage.

For most new imports, Gainz sends you to **Declare Holdings** first because current holdings tell Gainz whether imported buys and sells explain what you actually still hold.

On **Declare Holdings**:

1. Select an asset row.
2. Enter the amount you currently hold across wallets and exchanges.
3. Save declared holdings.
4. Review the status and guidance.

Gainz compares:

- `Calculated Net From Imported Buys/Sells`: buys minus sells.
- `Imported Net Including Transfers`: buys plus receives minus sells minus sends.
- `Declared Holdings`: what you say you actually hold today.

If the status is `Needs Review`, look for missing buys, missing disposals, sends, receives, gifts, income, losses, conversions, or overlapping source files.

If your records show you currently hold only a few assets, use **Bulk Current Holdings**. Enter one row for each asset you still hold, add another row when needed, then let Gainz set every other tracked asset to zero in one revision. Review the confirmation before continuing.

![Gainz Reconcile holdings walkthrough]({{ '/assets/screenshots/gainz-holdings-accounting.png' | relative_url }})
{: .screenshot-frame }

## 6. Review Import Warnings And Source Issues

Use **Import** for source warnings and source-management decisions.

If Gainz shows import warnings, review them before relying on generated reports. The warning table shows source file, row number, date, type, asset, quantity, issue, likely category, and review decision.

For each warning, answer the plain-language question Gainz shows. For a `$0` withdrawal, Gainz compares the asset, quantity, and date with imported receive records. It tells you whether it found a possible destination or could not trace the withdrawal into the other imported records.

When no matching receive is found, Gainz asks whether the asset moved to another wallet/account you owned or left your ownership through a sale, swap, purchase, gift, or payment. If it left your ownership, record what you received and its documented USD fair market value at that time. Gainz does not infer a sale or invent a value from the missing receive alone. An own-account transfer without its receiving record stays open until you identify the destination, import the receive, or document the remaining uncertainty for research.

Use **Advanced import repair** only when the source row or mapped columns look wrong. In that path, open the source file, check the row number and USD spot/total USD value column, then re-import with Advanced Import if needed.

Unresolved warnings stay visible in Reports & Export and the audit packet.

## 7. Review Tax Evidence

Open **Tax Evidence** before generating a packet for a real filing review.

Use **Tax Evidence Inventory** to scan a local tax evidence folder or add one item at a time. Filenames and notes can suggest a document type, but they do not confirm that a return was filed or that no crypto activity applies.

After adding a file, choose **Review detected details** to check or correct its tax year and document type. You can continue without checking. Saving these details does not record filed amounts, confirm payment, or change whether the document is copied into a packet.

For supported CSV and XLSX evidence, Gainz can find multiple years from explicit `Year` or `Tax Year` columns and tax-year wording inside the file. It does not treat an unrelated four-digit dollar amount or generated date as a filing year. An IRS Record of Account is listed as filed-return/account evidence; it is not counted as a payment receipt or proof of a payment amount.

For broad folder scans, use the year, file type, include-keyword, and exclude-keyword filters. Scanned files are recorded as local references by default; Gainz does not copy them into audit packets unless you explicitly choose packet copy for a curated folder or evidence item.

Gainz skips likely app/output folders by default during tax evidence scans, including prior `gainz_audit_packet_*`, `audit_packets`, `exports`, `uploads`, `downloads`, `package`, and `90_Gainz_Product_Review_Archive` folders. This keeps generated packets, downloaded builds, and product-review archives from becoming duplicate evidence. When available, scan a curated year folder such as `01_Tax_Years`.

Review **Confirm Suggested Filed Totals**. Confirm or edit spreadsheet suggestions only after checking the official filed records. Readable PDFs may show unverified amounts with source pages; they cannot be submitted through the spreadsheet confirmation shortcut. Use **Review individual document facts** to record an amount with its scope and page. Image-only pages, conflicting amounts, and PDFs beyond the scan limits need manual review.

Gainz extracts suggestions only from supported filing/workbook evidence types and records the source row or field used for each value. Conflicting or suspicious values remain low confidence. Transaction exports, manifests, prior packet outputs, and product-review files are not treated as filed totals. A current open tax year without an explicit filed/amended/accepted status is labeled **Open tax year - filing not due**, not as a missing filing.

Use **Import Filed Totals from CSV** when you already have a year-by-year filed-total CSV. Gainz reports the actual number of rows imported and skipped. If a CSV only contains three years, Gainz imports three years and leaves the other evidence years visible for review.

## 8. Review Basis Links When Dashboard Asks

Gainz applies default FIFO basis links automatically when matching earlier acquisitions are available. Use **Auto Link** only when records changed, you need to recalculate, or you intentionally want to compare another supported basis method.

For a simple first review pass, use the automatic FIFO result. FIFO links sales to the oldest available acquisition lots first, then creates Form 8949-style rows from those links.

Repeat for assets with unlinked sales. If a sale still needs earlier basis, open **Reconcile**, then use the Guided Review Queue. A research note keeps the packet draft. To apply a professional-directed treatment, first select one mutually exclusive treatment, then record the event, proceeds, adjusted basis, acquisition-date method, evidence reference, named professional direction, and attestation in the Professional Resolution Worksheet. Review the exact before/after Form 8949 impact and explicitly apply it. Gainz links only the unresolved quantity of the exact sale, refreshes output, preserves a calculation receipt, and provides a reversal action.

If acquisition records truly cannot be reconstructed, the professional can choose **Use $0 basis for a conservative full-proceeds gain**. Gainz uses documented basis first, then treats only the remaining unsupported quantity as short-term gain with `$0` basis, leaves the unknown acquisition date blank in report rows, and records that the assumption may overstate tax. This action is never automatic and cannot be applied to an inferred group of sends. It is not proof of the missing history or a guarantee of the maximum possible tax liability.

![Gainz professional treatment calculation preview]({{ '/assets/screenshots/gainz-professional-resolution-preview.png' | relative_url }})
{: .screenshot-frame }

Use **Portfolio Review** when you need asset-level reconciliation status, current-lot estimates, sales rows, Form 8949 rows, or charts. It leads with the next review item and keeps raw calculation tables under advanced details.

![Gainz Stats and Charts advanced review page]({{ '/assets/screenshots/gainz-stats-charts.png' | relative_url }})
{: .screenshot-frame }

## 9. Open Reports And Export

Open **Reports & Export** when Dashboard says you are ready to review output, or when you want to see exactly what is blocking readiness.

The **Readiness Review** panel shows:

- Reconciliation checklist.
- Form 8949 row count.
- Form 8949 gain/loss total.
- Unlinked sales count.
- Holdings gaps.
- Holdings review items.
- Import warnings and review decisions.
- Possible overlapping source files.
- Tax evidence inventory items.
- Missing acquisition basis before sales.
- Next action.

Below readiness, **Current Holdings Estimate** translates declared holdings into a best-available performance view. For each asset, it shows declared quantity, the USD price and as-of source, estimated current value, supported remaining Buy-lot cost basis including preserved USD acquisition fees, unsupported-basis quantity, gain/loss for the supported quantity, and a separate conservative full-holdings gain estimate. A generic Receive row is not treated as proof of what the user paid. The conservative estimate treats only unsupported basis as `$0`; it does not claim the missing basis is resolved.

Enter a current USD price manually to keep the estimate fully offline. The optional **Refresh Public Prices** action requires confirmation and sends asset symbols such as `BTC-USD` to Coinbase Exchange. It does not send quantities, source files, transactions, holdings, or tax data. These are unrealized performance estimates; holding value by itself is not a sale. The estimates never change FIFO links, Form 8949, or packet tax totals.

If the status is `Not ready`, review the listed blockers before using the packet. Gainz should tell you whether the blockers are current-holdings gaps, unreviewed import warnings, missing basis before sales, overlapping source files, missing tax evidence, or draft-only research items.

![Gainz Reports and Export readiness panel]({{ '/assets/screenshots/gainz-export-audit-readiness.png' | relative_url }})
{: .screenshot-frame }

## 10. Use The Guided Review Queue

If **Reports & Export** shows open work order items, click **Start guided review**.

The guided queue shows one unresolved item at a time. The decision fields and buttons appear before the deeper Gap Investigator details so you can record the outcome first, then expand your reasoning when needed:

- Issue.
- Why it matters.
- Recommended action.
- Asset, year, date, and source file when available.
- A link to the related page.
- Gap Investigator details: what Gainz knows, what Gainz does not know, likely explanations, evidence to look for, and plain-language questions.

Choose the review decision that matches what you found. Draft/research decisions document uncertainty but do not clear the underlying calculation blocker:

- `Apply Professional-Directed Treatment` for an evidence-supported missing-basis position whose professional direction the user has recorded.
- `Use $0 basis for a conservative full-proceeds gain` for an exact unsupported quantity when a CPA, EA, or tax professional directs that capital-gain assumption and the user records the direction and attestation.
- `Import missing records`
- `Classify documented send as disposal`
- `Keep as owner transfer`
- `Document $0-basis assumption for professional review` as a draft workpaper choice, or record professional direction in the worksheet, review the calculation impact, and explicitly apply it. Gainz does not verify the reviewer's identity or credentials, and applied resolutions remain reversible.
- `Needs research`
- `Leave unresolved for draft only`
- `Sent to CPA`

It is valid to choose an unresolved state when you do not know yet. Gainz keeps the item as a draft blocker and documents the uncertainty instead of forcing a guess. If the professional instead chooses the conservative calculation path, that choice is explicit: Gainz does not silently treat sends as sales or reuse disposition-date market value as acquisition basis.

Add user memory notes, files checked, and a CPA or future-research question when helpful. After saving, Gainz moves to the next open item. These decisions are saved into the reconciliation work order, dashboard readiness state, generated audit packet files, and the unknown gap memo outputs.

Use **Skip for now** when you need to keep moving without recording a decision yet. When every current work order item has a decision, Gainz shows an all-reviewed completion state and points you back to packet preview.

## 11. Expand Review Details Only When Needed

Reports & Export keeps raw evidence tables collapsed under **Review Details** so the page starts with the decision-making workflow.

Expand **Review Details** when you need row-level evidence for:

- Missing acquisition basis.
- Import warning decisions.
- Holdings explanations.
- Unknown gap memos.
- Source overlaps.
- Tax evidence inventory.
- Form 8949 totals.

Use those tables for review and documentation, not as the first place to decide what to do next.

## 12. Generate Outputs

On **Reports & Export**, choose an output folder and create:

- Excel workbook export.
- Audit packet.

Before generating an audit packet, review **Audit Packet Preview**. It shows:

- Copied files count.
- Reference-only tax evidence count.
- Missing evidence paths count.
- Draft or reconciliation-complete status, with professional filing review still required.
- Unresolved blockers and warnings.
- Output folder.
- Packet name pattern.

Reference only means the file path or label is listed, but the file is not copied. Copied means the file is included inside the audit packet and appears in the manifest with hashes.

If blockers remain, Gainz can generate draft output only after you check the visible draft acknowledgement box. If you click generate first, Gainz moves focus back to that acknowledgement and explains that draft output still has unresolved review items. Draft output is marked in the filename and inside the generated workbook or packet status files.

After Gainz generates an audit packet, it opens a packet success screen with:

- Packet path.
- Draft or reconciliation-complete status, with professional filing review still required.
- Copied files count.
- Reference-only evidence count.
- Missing evidence paths count.
- Packet size and generated timestamp.
- Copy packet path.
- Copy CPA summary.
- Open packet folder.
- Open `README_FIRST.md`.
- The first files to review.

The audit packet includes:

- `README_FIRST.md`, `PACKET_STATUS.md`, `FOR_CPAS.md`, `CPA_HANDOFF.md`, and `PRIVACY_AND_EVIDENCE_HANDLING.md` at the packet root.
- Excel workbook with a visible `Packet Status` sheet plus transactions, stats, links, sales, and 8949 sheets.
- Form 8949 short-term and long-term detail CSVs.
- Form 8949 totals CSV and JSON.
- Tax filing review CSV and JSON.
- Tax evidence inventory CSV and JSON.
- Suggested filed totals CSV and JSON.
- Reconciliation work order CSV and Markdown.
- Professional resolution workpaper CSV and workbook sheet with the event, proceeds, basis, acquisition-date method, evidence, named reviewer direction, user-entered attestation, target sale ID, adjustment lot ID, assumption disclosure, before/after receipt, reversal status, and calculation-applied status.
- Unknown gap memo CSV and Markdown for unresolved items documented as research or CPA questions.
- Holdings reconciliation CSV.
- Current holdings lots CSV.
- Import warnings CSV with active warnings and preserved review decisions for warnings that were later cleared by source updates.
- Missing basis review CSV.
- Source overlap review CSV.
- Source files copied into the packet when they are still available on disk.
- Tax evidence references by default, plus tax evidence files copied only when explicitly marked for packet copy.
- Evidence manifest.
- Packet inventory.
- SHA-256 hashes.
- Methodology memo.
- `DRAFT_NOT_FILING_READY.md` when unresolved blockers or warnings remain.

## 13. Review Before Filing

Gainz is documentation support. It is not tax, legal, accounting, filing, or financial advice.

Before filing, review outputs yourself and with a qualified tax professional. Pay special attention to import warnings, unlinked sales, holdings review items, manually reclassified transactions, and any asset whose source history is incomplete.
