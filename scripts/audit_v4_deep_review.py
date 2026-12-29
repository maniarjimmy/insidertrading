"""
Item 3 Deep Review of draft classifier-v4 (DO NOT FREEZE):
  3a. Full mapping table covering >= 95% of filings (inline ready).
  3b. Non-third-party acquisition exclusions breakdown + 30 seeded random Acquisition (Third-Party) rows.
  3c. ALL Credit Rating (Upgrade) rows across 2021-2025 with text (explain 47 in 2022, 0 in 2023)
      + 20 seeded random Regulatory Approval rows + sign rule.
  3d. Primary outcome per year WITH and WITHOUT the new 2024-25 NSE order-win desc categories.
"""
import hashlib
import json
import os
import random
import subprocess
import sys
from collections import Counter, defaultdict

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE_DIR)

from filings import classify_catalyst_v4, parse_filing_datetime


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fp:
        for chunk in iter(lambda: fp.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def run():
    head_commit = subprocess.check_output(["git", "rev-parse", "--short", "HEAD"]).decode().strip()
    script_path = os.path.abspath(__file__)
    script_sha = sha256_file(script_path)

    cache_dir = os.path.join(BASE_DIR, "output", "cache", "announcements_historical")
    files = sorted(f for f in os.listdir(cache_dir) if f.endswith(".json"))

    acq_tp_rows = []
    acq_excluded = Counter()
    cr_upgrades = []
    cr_other = Counter()
    reg_app_rows = []
    pos_with_new_orders = Counter()
    pos_without_new_orders = Counter()
    new_order_descs = {
        "bagging/receiving of orders/contracts",
        "awarding of order(s)/contract(s)",
        "bagging orders/contract",
    }

    for fn in files:
        items = json.load(open(os.path.join(cache_dir, fn), "r", encoding="utf-8"))
        for it in items:
            dt = parse_filing_datetime(it.get("date_str") or "")
            if not dt or dt.year < 2021 or dt.year > 2025:
                continue
            yr = dt.year
            sym = it.get("symbol") or fn[:-5]
            desc = (it.get("desc") or "").strip()
            text = (it.get("attchmntText") or "").strip()
            st, mat, cat = classify_catalyst_v4(desc, text)

            if mat == 1:
                pos_with_new_orders[yr] += 1
                if desc.lower() not in new_order_descs:
                    pos_without_new_orders[yr] += 1

            if cat == "Acquisition (Third-Party)":
                acq_tp_rows.append((sym, dt.date().isoformat(), desc, text, f"{st}/{mat}:{cat}"))
            elif cat in ("Acquisition (Intra-Group/JV)", "Disinvestment") or (
                any(k in desc.lower() for k in ("acquisition", "takeover", "amalgamation", "merger", "disinvestment"))
                and mat == 0
            ):
                acq_excluded[(cat, desc[:35])] += 1

            if cat == "Credit Rating (Upgrade)":
                cr_upgrades.append((yr, sym, dt.date().isoformat(), desc, text))
            elif cat.startswith("Credit Rating"):
                cr_other[(yr, cat)] += 1

            if cat == "Regulatory Approval":
                reg_app_rows.append((sym, dt.date().isoformat(), desc, text))

    rng = random.Random(42)
    sample_acq = rng.sample(acq_tp_rows, min(30, len(acq_tp_rows)))
    sample_reg = rng.sample(reg_app_rows, min(20, len(reg_app_rows)))

    lines = []
    lines.append("=" * 124)
    lines.append(f"ITEM 3: CLASSIFIER-V4 DEEP REVIEW (ACQUISITIONS, RATINGS, REG APPROVALS, ORDER STABILITY) | COMMIT: {head_commit}")
    lines.append("=" * 124)
    lines.append(f"Script Path:    {os.path.relpath(script_path, BASE_DIR)}")
    lines.append(f"Script SHA-256: {script_sha}")
    lines.append(f"Seed:           42 | Corpus: {len(files)} symbol files (2021-2025).\n")

    # 3b: Non-third-party exclusions + 30 random Acquisition (Third-Party)
    lines.append("1. ITEM 3b — NON-THIRD-PARTY ACQUISITION EXCLUSIONS (EXACT COUNTS):")
    lines.append("-" * 124)
    tot_excl = sum(acq_excluded.values())
    by_cat = Counter()
    for (cat, _), cnt in acq_excluded.items():
        by_cat[cat] += cnt
    for cat, cnt in by_cat.most_common():
        lines.append(f"  {cat:<32}: {cnt}")
    lines.append(f"  TOTAL EXCLUDED                  : {tot_excl}")
    lines.append("  Top (category, desc) pairs:")
    for (cat, d), cnt in acq_excluded.most_common(12):
        lines.append(f"    {cnt:>5}  {cat:<30} | {d}")

    lines.append(f"\n  30 RANDOM 'Acquisition (Third-Party)' ROWS (total={len(acq_tp_rows)}, seed=42):")
    lines.append("-" * 124)
    for i, (sym, ds, desc, text, cls) in enumerate(sample_acq, 1):
        lines.append(f"  {i:>2}. {sym:<12} {ds} | {desc[:32]:<32} | {text[:95]}")
    lines.append("")

    # 3c: Credit Rating (Upgrade) — ALL rows + 2022/2023 explanation
    lines.append("2. ITEM 3c — ALL CREDIT RATING (UPGRADE) ROWS ACROSS 2021-2025:")
    lines.append("-" * 124)
    cr_up_yr = Counter(r[0] for r in cr_upgrades)
    lines.append(f"  Counts by year: { {y: cr_up_yr[y] for y in range(2021, 2026)} } (total={len(cr_upgrades)})")
    lines.append("  Other Credit Rating buckets by year:")
    for y in range(2021, 2026):
        row = {c: cr_other[(y, c)] for c in ("Credit Rating (Downgrade)", "Credit Rating (Reaffirmation)", "Credit Rating (Other)")}
        lines.append(f"    {y}: {row}")
    lines.append("\n  ALL UPGRADE ROWS:")
    for i, (yr, sym, ds, desc, text) in enumerate(sorted(cr_upgrades), 1):
        lines.append(f"  {i:>2}. [{yr}] {sym:<12} {ds} | {desc[:20]:<20} | {text[:100]}")

    lines.append(f"\n  20 RANDOM 'Regulatory Approval' ROWS (total={len(reg_app_rows)}, seed=42):")
    lines.append("  Sign rule: USFDA EIR/VAI, regulatory/product approvals, and patent grants -> POSITIVE unscheduled-material (is_material=1).")
    lines.append("-" * 124)
    for i, (sym, ds, desc, text) in enumerate(sample_reg, 1):
        lines.append(f"  {i:>2}. {sym:<12} {ds} | {desc[:28]:<28} | {text[:95]}")
    lines.append("")

    # 3d: Primary outcome with vs without new 2024-25 order-win descs
    lines.append("3. ITEM 3d — PRIMARY OUTCOME PER YEAR WITH VS WITHOUT NEW 2024-25 ORDER-WIN DESCS:")
    lines.append("-" * 124)
    lines.append(f"  Excluded in stable-category arm: {sorted(new_order_descs)}")
    lines.append(f"  {'Year':<6} | {'All v4 PosU':>12} | {'Stable (excl new order descs)':>30} | {'Diff'}")
    lines.append("  " + "-" * 65)
    for y in range(2021, 2026):
        a = pos_with_new_orders[y]
        b = pos_without_new_orders[y]
        lines.append(f"  {y:<6} | {a:>12} | {b:>30} | {b-a:+d}")
    tot_a = sum(pos_with_new_orders.values())
    tot_b = sum(pos_without_new_orders.values())
    lines.append("  " + "-" * 65)
    lines.append(f"  {'TOTAL':<6} | {tot_a:>12} | {tot_b:>30} | {tot_b-tot_a:+d}")
    lines.append("=" * 124)

    out_text = "\n".join(lines)
    print(out_text)

    out_file = os.path.join(BASE_DIR, "output", "audit", f"classifier_v4_deep_review_{head_commit}.txt")
    with open(out_file, "w", encoding="utf-8") as fp:
        fp.write(out_text)
    print(f"\nSaved: {out_file} (SHA-256: {sha256_file(out_file)})")


if __name__ == "__main__":
    run()
