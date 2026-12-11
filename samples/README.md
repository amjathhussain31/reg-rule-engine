# Sample circulars (RBI)

Regulator: Reserve Bank of India (owner decision 2026-12-11). All three files are public RBI documents: data class
**PUBLIC**. They are test inputs for ingestion (P4) and the agents (P5); `tests/integration/test_samples_rbi.py`
asserts the expected outcomes below.

| File | Status | Expected pipeline outcome |
|---|---|---|
| `rbi/emandate-framework-2026.pdf` | **Live** (RBI/DPSS/2026-27/396, CO.DPSS.POLC.No.S56/02.14.003/2026-27, April 21, 2026). Consolidates the earlier e-mandate circulars (clause 11 repeals them). | Main example. Parses into clauses 1 to 11 with sub-items; no watermark, no hidden text; status `live`, draftable. Obligations from clauses 4 to 10 (registration with AFA, validity period, pre-transaction notification, AFA-free limits in 8(a)/(b), no charges). Rules are drafted from it. |
| `rbi/upi-lite-offline-amendment-2024.pdf` | **Subsumed** into the offline framework CO.DPSS.POLC.No.S1264/02-14-003/2021-2022 dated January 03, 2022 (rotated watermark on the page says so). | Watermark read as `Subsumed within RBI circular CO.DPSS.POLC.No.S1264/02-14-003/2021-2022 dated January 03, 2022`; status `subsumed`, parent recorded, `draftable = False`. Applicability flags it as subsumed and points to the parent. **No live rule is drafted from it alone.** The watermark text never enters a clause. |
| `rbi/kyc-amendment-2024.pdf` | Amendment (DOR.AML.REC.49/14.01.001/2024-25, November 06, 2024) to the Master Direction - KYC Direction, 2016. The PDF carries a rotated **"Withdrawn"** watermark. Probably superseded by the Commercial Banks KYC Directions 2025: **UNVERIFIED** (the RBI site, www.rbi.org.in, is blocked by this session's network policy, checked 2026-12-11). | Watermark read; status `withdrawn`, `draftable = False`; flagged as an amendment of the 2016 KYC Master Direction; paragraph cross references (10(f), 37, 38, 56(h), 56(j)) extracted. No live rule is drafted from it. |
