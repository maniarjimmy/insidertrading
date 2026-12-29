"""
Item 5: Export blind 60-row labeling batch for draft classifier-v4 primary review.
NO classifier labels are written to the CSV!
Stratification (seed=20261229):
  - 30 Acquisition (Third-Party)
  - 10 Order Win (old/stable descs, EXCLUDING the 3 new 2024-25 order-win descs)
  - 10 Production Commencement / Regulatory Approval
  - 10 Non-material rows with desc in {Updates, General Updates, Press Release}
Columns: id, symbol, date, desc, attchmntText, url, user_label, user_notes
"""
import csv
import json
import os
import random
import subprocess
import sys
import hashlib

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE_DIR)

from filings import classify_catalyst_v4, parse_filing_datetime

SEED = 20261229
CACHE_DIR = os.path.join(BASE_DIR, "output", "cache", "announcements_historical")
OUT_CSV = os.path.join(BASE_DIR, "output", "labeling_batch_v4_primary.csv")
KEY_JSON = os.path.join(BASE_DIR, "output", "audit", "labeling_batch_v4_primary_key_private.json")

NEW_ORDER_DESCS = {
    "awarding of order(s)/contract(s)",
    "bagging orders/contract",
    "bagging/receiving of orders/contracts",
}


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fp:
        for chunk in iter(lambda: fp.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def main():
    rng = random.Random(SEED)
    b_acq, b_ord, b_pr, b_nonmat = [], [], [], []
    # Also verify buyback & ESG regressions across the whole 1,006-symbol corpus!
    bb_count = esg_count = 0

    for fn in sorted(os.listdir(CACHE_DIR)):
        if not fn.endswith(".json"):
            continue
        sym = fn[:-5]
        items = json.load(open(os.path.join(CACHE_DIR, fn), "r", encoding="utf-8"))
        for it in items:
            dt = parse_filing_datetime(it.get("date_str") or "")
            if not dt or dt.year < 2021 or dt.year > 2025:
                continue
            desc = (it.get("desc") or "").strip()
            att = (it.get("attchmntText") or "").strip()
            url = (it.get("url") or "").strip()
            st, mat, cat = classify_catalyst_v4(desc, att)
            if cat == "Buyback":
                bb_count += 1
            elif cat == "ESG Rating":
                esg_count += 1

            rec = {
                "symbol": sym,
                "date": dt.date().isoformat(),
                "desc": desc,
                "attchmntText": att,
                "url": url,
                "_stratum": cat,
                "_st": st,
                "_mat": mat,
            }
            desc_lc = desc.lower()
            if mat == 1 and cat == "Acquisition (Third-Party)":
                b_acq.append(rec)
            elif mat == 1 and cat == "Order Win" and desc_lc not in NEW_ORDER_DESCS:
                b_ord.append(rec)
            elif mat == 1 and cat in ("Production Commencement", "Regulatory Approval"):
                b_pr.append(rec)
            elif mat == 0 and desc_lc in ("updates", "general updates", "press release"):
                b_nonmat.append(rec)

    def pick_diverse(pool, k, max_per_sym=2):
        rng.shuffle(pool)
        out, used_sym = [], {}
        for r in pool:
            if used_sym.get(r["symbol"], 0) >= max_per_sym:
                continue
            out.append(r)
            used_sym[r["symbol"]] = used_sym.get(r["symbol"], 0) + 1
            if len(out) == k:
                break
        return out

    s_acq = pick_diverse(b_acq, 30, 2)
    s_ord = pick_diverse(b_ord, 10, 2)
    s_pr = pick_diverse(b_pr, 10, 2)
    s_nm = pick_diverse(b_nonmat, 10, 2)

    combined = s_acq + s_ord + s_pr + s_nm
    rng.shuffle(combined)  # shuffle order so batch is truly blind

    os.makedirs(os.path.dirname(OUT_CSV), exist_ok=True)
    with open(OUT_CSV, "w", newline="", encoding="utf-8") as fp:
        w = csv.DictWriter(fp, fieldnames=["id", "symbol", "date", "desc", "attchmntText", "url", "user_label", "user_notes"])
        w.writeheader()
        for i, r in enumerate(combined, 1):
            w.writerow({
                "id": i,
                "symbol": r["symbol"],
                "date": r["date"],
                "desc": r["desc"],
                "attchmntText": r["attchmntText"],
                "url": r["url"],
                "user_label": "",
                "user_notes": "",
            })

    # Write separate key file (NOT in CSV) for post-labeling scoring
    with open(KEY_JSON, "w", encoding="utf-8") as fp:
        json.dump(
            {
                "seed": SEED,
                "filings_py_sha256": sha256_file(os.path.join(BASE_DIR, "filings.py")),
                "pool_counts": {"acq": len(b_acq), "ord_stable": len(b_ord), "prod_reg": len(b_pr), "nonmat_generic": len(b_nonmat)},
                "reclassified_buyback_total": bb_count,
                "reclassified_esg_total": esg_count,
                "rows": [{"id": i, "symbol": r["symbol"], "date": r["date"], "stratum_cat": r["_stratum"], "v4_state": r["_st"], "v4_mat": r["_mat"]} for i, r in enumerate(combined, 1)],
            },
            fp,
            indent=2,
        )

    print(f"Seed: {SEED}")
    print(f"Corpus Buyback caught: {bb_count} | ESG Rating caught: {esg_count}")
    print(f"Pools: acq={len(b_acq)}, ord_stable={len(b_ord)}, prod_reg={len(b_pr)}, nonmat_generic={len(b_nonmat)}")
    print(f"Sampled: acq={len(s_acq)}, ord_stable={len(s_ord)}, prod_reg={len(s_pr)}, nonmat_generic={len(s_nm)} -> total={len(combined)}")
    print(f"Saved blind CSV: {OUT_CSV} (SHA-256: {sha256_file(OUT_CSV)})")
    print(f"Key file (do not peek before labeling): {KEY_JSON}")


if __name__ == "__main__":
    main()
