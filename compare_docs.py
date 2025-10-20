import argparse, json, sys, re, os
from datetime import datetime, timezone

FIX_FMT = "%Y-%m-%dT%H:%M:%SZ"

def iso_utc_now() -> str:
    """Return current UTC time in ISO format (timezone-aware)."""
    return datetime.now(timezone.utc).strftime(FIX_FMT)

def parse_args():
    p = argparse.ArgumentParser(description="Compare SP list and Quasar list JSON files")
    p.add_argument('-s', '--sp_items', required=True,
                   help='Path to SP list JSON or inline JSON')
    p.add_argument('-q', '--quasar_list_docs', required=True,
                   help='Path to Quasar list JSON or inline JSON')
    p.add_argument('--out', help='Output file (optional)')
    return p.parse_args()

def _strip_label_prefix(txt: str, expected_label: str) -> str:
    prefix = expected_label + ":"
    if txt.lstrip().startswith(prefix):
        return txt.lstrip()[len(prefix):].lstrip()
    return txt

def _extract_array_with_regex(txt: str):
    m = re.search(r"(\[.*\])", txt, flags=re.DOTALL)
    if not m:
        raise ValueError("Could not find a JSON array in input.")
    return json.loads(m.group(1))

def _load_list(arg_value: str, expected_label: str):
    """Load JSON data either from file or inline text"""
    if not os.path.exists(arg_value):
        if os.path.exists(arg_value + ".json"):
            arg_value += ".json"

    if os.path.exists(arg_value):
        with open(arg_value, "r", encoding="utf-8") as f:
            txt = f.read().strip()
    else:
        txt = arg_value.strip()

    txt = _strip_label_prefix(txt, expected_label)

    try:
        parsed = json.loads(txt)
        if isinstance(parsed, list):
            return parsed
        if isinstance(parsed, dict):
            if expected_label in parsed and isinstance(parsed[expected_label], list):
                return parsed[expected_label]
            if expected_label == "sp_items":
                maybe = parsed.get("sharepoint", {}).get("items")
                if isinstance(maybe, list):
                    return maybe
            if expected_label == "quasar_list_docs":
                maybe = parsed.get("quasar", {}).get("docs")
                if isinstance(maybe, list):
                    return maybe
        raise ValueError("JSON did not contain expected list.")
    except json.JSONDecodeError:
        return _extract_array_with_regex(txt)

def main():
    a = parse_args()
    sp_list = _load_list(a.sp_items, "sp_items")
    q_list  = _load_list(a.quasar_list_docs, "quasar_list_docs")

    # Build lookup for Quasar by filename
    q_map = {}
    for d in q_list:
        if not isinstance(d, dict):
            continue
        raw = (
            d.get("fileName")
            or d.get("filename")
            or d.get("name")
            or d.get("id")
            or d.get("doc_name")
            or d.get("original_filename")
            or d.get("Filename")
        )
        fname = str(raw).strip() if raw else ""
        if fname:
            q_map[fname.lower()] = d

    now_iso = iso_utc_now()

    # Output arrays
    active, archived, missing_in_quasar, missing_in_sharepoint = [], [], [], []

    # --- Check SP list against Quasar ---
    for it in sp_list:
        if not isinstance(it, dict):
            continue
        fname = str(it.get("FileName") or it.get("Filename") or "").strip()
        if not fname:
            continue

        q_doc = q_map.get(fname.lower())

        # If file not in Quasar
        if not q_doc:
            missing_in_quasar.append({
                "FileName": fname,
                "Status": "Missing in Quasar",
                "Action": "Insert file to Quasar",
                "DetectedAt": now_iso
            })
            continue

        # Compare fields if present in both
        sp_chunks = str(it.get("Chunks") or it.get("chunk_count") or "").strip()
        q_chunks = str(q_doc.get("chunk_count") or q_doc.get("Chunks") or "").strip()
        sp_date = str(it.get("MissingSinceDate") or it.get("Date") or "").strip()
        q_date = str(q_doc.get("last_update_time") or q_doc.get("Date") or "").strip()

        chunks_changed = (sp_chunks and q_chunks and sp_chunks != q_chunks)
        date_changed = (sp_date and q_date and sp_date != q_date)

        if chunks_changed or date_changed:
            # Determine reason
            if chunks_changed and date_changed:
                reason = "Chunks and date changed"
            elif chunks_changed:
                reason = "Chunks changed"
            else:
                reason = "Date changed"

            archived.append({
                "FileName": fname,
                "Status": "Archived",
                "Reason": reason,  # ✅ reason shown here per file
                "Action": "Update",
                "DetectedChange": {
                    "SP_Chunks": sp_chunks,
                    "Q_Chunks": q_chunks,
                    "SP_Date": sp_date,
                    "Q_Date": q_date
                },
                "DetectedAt": now_iso
            })
        else:
            active.append({
                "FileName": fname,
                "Status": "Active",
                "Action": "No action"
            })

    # --- Check Quasar list against SP (find files missing in SP) ---
    sp_names = {str(it.get("FileName") or it.get("Filename") or "").strip().lower() for it in sp_list if isinstance(it, dict)}
    for q in q_list:
        if not isinstance(q, dict):
            continue
        qname = (
            q.get("fileName")
            or q.get("filename")
            or q.get("name")
            or q.get("id")
            or q.get("doc_name")
            or q.get("original_filename")
            or q.get("Filename")
        )
        if not qname:
            continue
        qname = str(qname).strip()
        if qname.lower() not in sp_names:
            missing_in_sharepoint.append({
                "FileName": qname,
                "Status": "Missing in SharePoint",
                "Action": "Insert file to SharePoint",
                "DetectedAt": now_iso
            })

    # --- Build final output ---
    out_obj = {
        "active": active,
        "archived": archived,
        "missing_in_quasar": missing_in_quasar,
        "missing_in_sharepoint": missing_in_sharepoint,
        "summary": {
            "Active": len(active),
            "Archived": len(archived),
            "Missing in Quasar": len(missing_in_quasar),
            "Missing in SharePoint": len(missing_in_sharepoint)
        },
        "actions": {
            "Active": "No action",
            "Archived": "Update",
            "Missing in Quasar": "Insert file to Quasar",
            "Missing in SharePoint": "Insert file to SharePoint"
        },
        "checked_at": now_iso
    }

    out_txt = json.dumps(out_obj, ensure_ascii=False, indent=2)

    if a.out:
        with open(a.out, "w", encoding="utf-8") as f:
            f.write(out_txt)
        print(f"✅ Comparison complete. Results saved to {a.out}")
        print(json.dumps(out_obj["summary"], indent=2, ensure_ascii=False))
    else:
        print(out_txt)

if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        print(f"❌ Fatal error: {e}", file=sys.stderr)
        sys.exit(1)
