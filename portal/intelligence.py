"""Broker Portal v20 — intelligence: WhatsApp-update analysis and
project-summary parsing (pure logic over text + inventory)."""
import re

from .utils import clean, normalize_name, parse_number_token

def _update_type(text):
    t = clean(text).lower()
    if any(k in t for k in ["price", "السعر", "بقى", "بدل", "million", "مليون"]): return "Price Change"
    if any(k in t for k in ["sold", "sold out", "مباع", "اتباع", "محجوز", "reserved", "reserve"]): return "Availability"
    if any(k in t for k in ["delivery", "تسليم"]): return "Delivery"
    if any(k in t for k in ["payment", "installment", "قسط", "تقسيط", "مقدم", "dp"]): return "Payment Plan"
    if any(k in t for k in ["discount", "خصم"]): return "Discount"
    if any(k in t for k in ["new unit", "new availability", "وحدة جديدة", "متاح"]): return "New Availability"
    if any(k in t for k in ["area", "space", "مساحة", "متر"]): return "Unit Specification"
    return "General Update"


def _money_numbers(text):
    out=[]
    for m in re.finditer(r'(?<!\w)(\d+(?:[\.,]\d+)?)(?:\s*)(m|million|mn|k|egp|ج|مليون)?\b', text, re.I):
        raw=m.group(0).strip()
        n=parse_number_token(raw)
        if n is not None:
            out.append((raw,n))
    return out


def analyze_update_text(source_text, inventory):
    """Create a safe, review-first WhatsApp update summary without mutating inventory.

    This intentionally treats WhatsApp text as untrusted input. It extracts likely
    project context and change lines, but never writes to listings.
    """
    projects=[]
    seen=set()
    for x in inventory:
        name=clean(x.get('project'))
        if name and normalize_name(name) not in seen:
            projects.append(name); seen.add(normalize_name(name))
    projects.sort(key=len, reverse=True)
    lines=[clean(x) for x in source_text.splitlines() if clean(x)]
    detected=[]; current_project='Unmatched / Review'
    for line in lines:
        low=normalize_name(line)
        for project in projects:
            if normalize_name(project) and normalize_name(project) in low:
                current_project=project
                break
        # Skip pure greeting/date lines unless they carry a change signal.
        typ=_update_type(line)
        signal=typ != 'General Update' or any(k in line.lower() for k in ['new','update','تحديث','بقى','بدل','available','متاح'])
        if signal:
            nums=_money_numbers(line)
            spaces=re.findall(r'(?<!\w)(\d+(?:\.\d+)?)\s*(?:m²|m2|sqm|متر|m)(?![a-z])', line, re.I)
            detected.append({
                'project': current_project,
                'type': typ,
                'source_line': line,
                'numbers': [n for _,n in nums],
                'spaces': spaces,
                'confidence': 0.92 if current_project != 'Unmatched / Review' else 0.55
            })
    grouped=[]
    by={}
    for d in detected:
        by.setdefault(d['project'], []).append(d)
    for project, items in by.items():
        grouped.append({'project':project,'updates':items})
    return {
        'title':'WhatsApp Project Update Summary',
        'source_lines':len(lines),
        'projects_affected':len(grouped),
        'updates_detected':len(detected),
        'groups':grouped,
        'note':'Review each detected change against the original WhatsApp message before editing live inventory.'
    }


def parse_project_summary(raw_text):
    """Conservative local extractor for pasted project summaries. Never invents missing values."""
    text = clean(raw_text)
    lines = [re.sub(r"\s+", " ", x).strip(" •-*\t") for x in text.splitlines() if x.strip()]
    joined = "\n".join(lines)
    result = {"project":"", "developer":"", "location":"", "project_location":"", "company_location":"",
              "description":"", "delivery":"", "finishing":"", "maintenance":"", "payment_plan":"",
              "bedrooms":"", "units":[], "source_text":text}

    # Project/developer: explicit labels first, then a common "Project by Developer" heading.
    for line in lines:
        m = re.match(r"(?i)(?:project(?: name)?|project)\s*[:：-]\s*(.+)", line)
        if m and not result["project"]: result["project"] = m.group(1).strip()
        m = re.match(r"(?i)developer\s*[:：-]\s*(.+)", line)
        if m and not result["developer"]: result["developer"] = m.group(1).strip()
    if not result["project"] and lines:
        head = lines[0]
        m = re.match(r"(.+?)\s+(?:by|developed by)\s+(.+)", head, re.I)
        if m:
            result["project"], result["developer"] = m.group(1).strip(), m.group(2).strip()
        elif not re.search(r"\d", head) and len(head) < 90 and not re.search(r"(?i)location|delivery|payment|developer", head):
            result["project"] = head

    patterns = {
        "location": [r"(?i)(?:location|area|destination)\s*[:：-]\s*(.+)"],
        "project_location": [r"(?i)(?:address|project location|road|km\s*\d+[^,]*)\s*[:：-]\s*(.+)"],
        "company_location": [r"(?i)(?:company location|developer location|hq)\s*[:：-]\s*(.+)"],
        "delivery": [r"(?i)(?:delivery|deliver(?:y date)?|handover)\s*[:：-]?\s*(?:in|by)?\s*(20\d{2}|ready to move|\d+\s*months?)"],
        "finishing": [r"(?i)(fully finished(?:\s+and\s+furnished)?|semi[- ]finished|core\s*&\s*shell|finished|furnished)"],
        "maintenance": [r"(?i)maintenance\s*[:：-]?\s*(\d+(?:\.\d+)?\s*%?)"],
        "bedrooms": [r"(?i)(\d+)\s*(?:bedrooms?|beds?)"],
    }
    for field, pats in patterns.items():
        for pat in pats:
            m = re.search(pat, joined)
            if m:
                result[field] = (m.group(1) if m.lastindex else m.group(0)).strip()
                break
    if not result["location"]:
        for line in lines:
            area_match = re.search(r"(?i)\b(ain sokhna|sokhna|new cairo|east cairo|west cairo|new capital|sheikh zayed|new zayed|6th of october|north coast|ras el hekma|alexandria)\b", line)
            if area_match:
                result["location"] = area_match.group(1).title()
                if "," in line: result["project_location"] = line
                break
    pay_lines=[]
    for line in lines:
        if re.search(r"(?i)down payment|\bDP\b|installment|payment plan|\d+\s*years?", line):
            pay_lines.append(line)
    if pay_lines: result["payment_plan"] = " | ".join(dict.fromkeys(pay_lines))

    # Unit rows: require both a recognizable area and a price, so unrelated numbers are not turned into inventory.
    for line in lines:
        area = re.search(r"(?<![\w.])(\d+(?:\.\d+)?)\s*(?:m²|m2|sqm|m)\b", line, re.I)
        price = re.search(r"(?<![\w.])(\d+(?:\.\d+)?)\s*([kK]|M)\b", line)
        pm2 = re.search(r"(?i)(?:price\s*(?:/|per)\s*m(?:²|2)?|m(?:²|2)\s*price)\s*[:：-]?\s*([\d,.]+(?:\s*[kKmM])?)", line)
        if not area or not price: continue
        unit_type = "Apartment"
        tm = re.search(r"(?i)\b(studio|apartment|chalet|villa|townhouse|twin house|duplex|commercial|office)\b", line)
        if tm: unit_type = tm.group(1).title()
        outdoor = ""
        om = re.search(r"(?i)\b(garden|roof|terrace)\b", line)
        if om: outdoor = om.group(1).title()
        beds = ""
        bm = re.search(r"(?i)(\d+)\s*(?:bedrooms?|beds?)", line)
        if bm: beds = bm.group(1)
        elif result["bedrooms"]: beds = result["bedrooms"]
        additional = []
        if outdoor: additional.append(f"Outdoor: {outdoor}")
        if beds: additional.append(f"Bedrooms: {beds}")
        result["units"].append({"unit_type":unit_type,"space":area.group(1),"total_price":price.group(0).replace(" ",""),
                                "price_m2":(pm2.group(1).replace(" ","") if pm2 else ""),"payment_plan":result["payment_plan"],"delivery":result["delivery"],
                                "finishing":result["finishing"],"maintenance":result["maintenance"],
                                "additional_fields":"\n".join(additional),"source_line":line})
    # Keep original wording as description context when no separate description exists.
    result["description"] = "Imported from pasted summary; verify all extracted fields against the source."
    return result


def update_summary_text(summary):
    lines=['TODAY\'S PROJECT UPDATES','']
    for idx,g in enumerate(summary.get('groups',[]),1):
        lines += [f"{idx:02d} — {g['project']}"]
        for u in g.get('updates',[]):
            line=f"- {u['type']}: {u['source_line']}"
            lines.append(line)
        lines.append('')
    if not summary.get('groups'):
        lines.append('No clear project updates were detected. Review the pasted messages manually.')
    return '\n'.join(lines).strip()
