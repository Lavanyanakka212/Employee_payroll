"""Optional GenAI enhancement: explain a *verified* salary breakdown using *approved* policies only.

Design:
  * The numbers always come from the Payroll row computed by payroll.py (never from the model).
  * The policy text comes only from policies.json.
  * Default mode is a deterministic template explanation (no network, no AI).
  * If ANTHROPIC_API_KEY is set, Claude writes a friendlier explanation from the same facts+policies.
    The output is checked: any number that is not in the verified facts/policies is rejected and the
    deterministic explanation is used instead.
"""
import json
import os
import re
import urllib.request

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
MODEL = os.environ.get("ANTHROPIC_MODEL", "claude-sonnet-4-6")


def load_policies():
    with open(os.path.join(BASE_DIR, "policies.json"), encoding="utf-8") as f:
        return json.load(f)


def inr(x):
    return f"Rs. {x:,.2f}"


def g(x):
    return f"{x:g}"


def facts(p, s):
    return {
        "month": p["month"], "working_days": p["working_days"], "payable_days": p["payable_days"],
        "lop_days": p["lop_days"], "basic": p["basic"], "hra": p["hra"], "da": p["da"],
        "transport": p["transport"], "medical": p["medical"], "other_allowance": p["other_allowance"],
        "gross": p["gross"], "pf": p["pf"], "professional_tax": p["prof_tax"], "income_tax": p["income_tax"],
        "lop_deduction": p["lop_deduction"], "total_deductions": p["total_deductions"], "net_pay": p["net_pay"],
        "hra_pct": s["hra_pct"], "da_pct": s["da_pct"], "pf_pct": s["pf_pct"], "tax_pct": s["tax_pct"],
        "status": p["status"],
    }



def deterministic(p, s):
    """Returns list of (policy_id, sentence)."""
    L = []
    L.append(("POL-01", f"Your gross salary is {inr(p['gross'])}: Basic {inr(p['basic'])} + HRA {inr(p['hra'])} + "
              f"DA {inr(p['da'])} + Transport {inr(p['transport'])} + Medical {inr(p['medical'])} + "
              f"Other {inr(p['other_allowance'])}."))
    L.append(("POL-02", f"HRA is {g(s['hra_pct'])}% and DA is {g(s['da_pct'])}% of your Basic pay."))
    L.append(("POL-03", f"There were {p['working_days']} working days (Mon-Sat) this month and you were payable "
              f"for {g(p['payable_days'])} of them."))
    if p["lop_days"] > 0:
        L.append(("POL-05", f"You had {g(p['lop_days'])} Loss of Pay day(s), so {inr(p['lop_deduction'])} was deducted "
                  f"({inr(p['gross'])} / {p['working_days']} days x {g(p['lop_days'])})."))
    else:
        L.append(("POL-05", "You had no Loss of Pay days, so nothing was deducted for attendance."))
    if p["proration_note"]:
        L.append(("POL-12", p["proration_note"] + "."))
    if p["payable_days"] == 0:
        L.append(("POL-13", "You had no payable days this month, so no salary is payable and PF, professional tax "
                  "and income tax are not withheld."))
    L.append(("POL-07", f"Provident Fund is {g(s['pf_pct'])}% of Basic = {inr(p['pf'])}."))
    L.append(("POL-08", f"Professional tax is a fixed {inr(p['prof_tax'])}."))
    if s["tax_pct"] > 0:
        L.append(("POL-09", f"Estimated income tax is {g(s['tax_pct'])}% of (gross - LOP deduction - PF) = "
                  f"{inr(p['income_tax'])}."))
    else:
        L.append(("POL-09", "No income tax is withheld for you under your current salary structure."))
    L.append(("POL-10", f"Total deductions are {inr(p['total_deductions'])}, so net pay = {inr(p['gross'])} - "
              f"{inr(p['total_deductions'])} = {inr(p['net_pay'])}."))
    L.append(("POL-11", f"Payment status: {p['status']}" + (f" on {p['paid_on']}." if p["paid_on"] else ".")))
    return L


def _numbers(text):
    out = set()
    for m in re.findall(r"\d[\d,]*\.?\d*", text):
        try:
            out.add(round(float(m.replace(",", "").rstrip(".")), 2))
        except ValueError:
            pass
    return out


def _call_claude(fact_dict, policies):
    prompt = (
        "You explain a payslip to an employee in plain, friendly English.\n"
        "RULES: Use ONLY the verified numbers in FACTS and the rules in POLICIES. Do not calculate new numbers, "
        "do not round, do not give tax or legal advice, and do not invent policies. Cite policy ids like "
        "[POL-05] after the sentence they support. Keep it under 220 words, as short bullet points.\n\n"
        f"FACTS (verified, JSON):\n{json.dumps(fact_dict)}\n\nPOLICIES (approved):\n"
        + "\n".join(f"{p['id']}: {p['text']}" for p in policies))
    body = json.dumps({"model": MODEL, "max_tokens": 700,
                       "messages": [{"role": "user", "content": prompt}]}).encode()
    req = urllib.request.Request(
        "https://api.anthropic.com/v1/messages", data=body, method="POST",
        headers={"content-type": "application/json", "x-api-key": os.environ["ANTHROPIC_API_KEY"],
                 "anthropic-version": "2023-06-01"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        data = json.load(resp)
    return "".join(b.get("text", "") for b in data.get("content", []) if b.get("type") == "text")


def explain(p, s):
    pol = load_policies()
    base = deterministic(p, s)
    titles = {x["id"]: x for x in pol}
    result = {"mode": "template", "lines": [{"policy": pid, "title": titles[pid]["title"], "text": t}
                                              for pid, t in base], "ai_text": None, "note": None}
    if not os.environ.get("ANTHROPIC_API_KEY"):
        return result
    try:
        f = facts(p, s)
        text = _call_claude(f, pol)
        allowed = set()
        for v in f.values():
            if isinstance(v, (int, float)):
                allowed.add(round(float(v), 2))
        for x in pol:
            allowed |= _numbers(x["text"]) | _numbers(x["id"])
        allowed |= {float(p["month"][:4]), float(p["month"][5:])}
        bad = [n for n in _numbers(text) if n not in allowed]
        if bad:
            result["note"] = "AI explanation rejected (contained unverified numbers); showing the standard explanation."
        else:
            result["mode"], result["ai_text"] = "ai", text
    except Exception as e:  # network / API failure -> graceful fallback
        result["note"] = f"AI explanation unavailable ({type(e).__name__}); showing the standard explanation."
    return result
