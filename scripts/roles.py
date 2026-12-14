"""Deterministic role classification for finance job titles (no LLM, fully testable).

classify(title, department) -> {
    "family":    trading | quant_research | quant_trading | quant_dev | structuring | sales | banking |
                 research | risk | data | software | operations | corporate | other,
    "seniority": intern | entry | mid | senior | lead | executive | unknown,
    "commodity": True when the title/department is about physical or financial commodities,
}

job_sectors(company, cls) decides which sector views a role belongs to:
  - a specialist company (role_filter "all") shows every role in its first sector,
    and also in its other sectors when the role is relevant there;
  - a diversified company (role_filter "sector": big banks, oil majors, utilities,
    asset managers) only keeps roles relevant to at least one of its sectors.
"""
import re

from common import sectors


def F(rx: str) -> re.Pattern:
    return re.compile(rx, re.I)


# Ordered: the first family whose pattern matches the title wins.
FAMILY_RULES = [
    ("corporate", F(r"\b(recruit\w*|talent acquisition|human resources|(hr|people) (business )?partner|\bhr\b|"
                    r"people (operations|team|experience)|payroll|legal|counsel|paralegal|compliance|surveillance|"
                    r"internal audit|auditor|accountant|accounting|\btax\b|fp&a|financial (planning|reporting|controller)|"
                    r"controller|office manager|receptionist|executive assistant|administrative|facilities|workplace|"
                    r"marketing|communications|public relations|events? (manager|coordinator)|investor relations|"
                    r"procurement|purchasing|\bkyc\b|\baml\b|anti[- ]money|sanctions|secretary|chef|cook|"
                    r"security guard|compensation|benefits|total rewards)\b")),
    ("structuring", F(r"\b(structurer|structurers|structuring)\b")),
    ("banking", F(r"\b(investment bank(ing|er|ers)?|m&a|mergers|acquisitions|corporate finance|ecm|dcm|"
                  r"equity capital markets|debt capital markets|leveraged finance|levfin|restructuring|"
                  r"financial sponsors|coverage banker|project finance|(global|industry|sector) banking|"
                  r"banking (analyst|associate|summer))\b")),
    ("investing", F(r"\b(portfolio manager|portfolio management|\bpm\b|investment (analyst|associate|professional|team|"
                    r"program\w*)|portfolio analyst|fundamental (equities|equity|analyst|research)|buy[- ]side|"
                    r"long[/ -]short|credit analyst|equity analyst|sector analyst|associate program)\b")),
    ("quant_trading", F(r"\b(quant(itative)?\s+trad(er|ers|ing)|algo(rithmic)?\s+trad(er|ers|ing)|"
                        r"systematic\s+trad(er|ers|ing)|electronic\s+trad(er|ers|ing)|trading\s+quant)\b")),
    ("quant_dev", F(r"\b(quant(itative)?\s+(developer|dev|engineer|software|programmer|technolog\w*)|qd|"
                    r"strats?\s+engineer|low[- ]latency|fpga)\b")),
    ("quant_research", F(r"\b(quant(itative)?\s+(research(er|ers)?|analyst|strategist|modell?er|associate|scientist)|"
                         r"qr|alpha research|research scientist|strats?|desk quant|quants?|"
                         r"quant(itative)?\s+(investment|investing|finance|research\w*|analytics|analysis|modell?ing))\b")),
    ("trading", F(r"\b(trader|traders|trading assistant|trading analyst|commercial analyst|trading desk|"
                  r"sales\s*(&|and)\s*trading|s&t|market maker|execution trader)\b")),
    ("sales", F(r"\b(sales|salesperson|origination|originator|business development|marketer|relationship manager|"
                r"client coverage|account manager)\b")),
    ("research", F(r"\b(research analyst|equity research|credit research|fixed income research|economist|strategist|"
                   r"market analyst|markets analyst|fundamental analyst|commodit(y|ies) analyst|freight analyst|"
                   r"supply (and|&) demand analyst|research associate|(macro|economic|credit|equity|fixed income|"
                   r"commodit\w*|market|sell[- ]side|investment|industry) research|research (program\w*|rotational)|"
                   r"(oil|crude|lng|natural gas|gas|power|electricity|energy|metals?|agri\w*|grains?|softs|coal|"
                   r"carbon|emissions|lpg|ngl|fuel|fundamentals?)\s+(market\s+)?analyst)\b")),
    ("risk", F(r"\b(risk|credit officer|counterparty|valuation|model validation|product control)\b")),
    ("data", F(r"\b(data scien\w*|machine learning|ml|ai|artificial intelligence|deep learning|nlp|llm|"
               r"data engineer\w*|data analyst|analytics)\b")),
    ("software", F(r"\b(software|developer|engineer|engineering|devops|sre|site reliability|programmer|"
                   r"c\+\+|python|java|full[- ]stack|front[- ]?end|back[- ]?end|infrastructure|network|cyber|"
                   r"security|it|technolog\w*|architect|platform|cloud|database|systems? admin\w*|application support|"
                   r"support engineer|help ?desk|service desk|desktop support)(?![\w+])")),
    ("operations", F(r"\b(operations|ops|settlement|settlements|scheduler|scheduling|logistics|chartering|charterer|"
                     r"shipping|freight|operator|middle office|back office|trade support|confirmations|clearing|"
                     r"reconciliation|onboarding|trade finance|contract administrat\w*|corporate actions|"
                     r"trade (coordinator|capture|processing|control)|trading services|loan services)\b")),
]

# "Trading" as a bare word means front office unless it qualifies a support function.
TRADING_WORD = F(r"\btrading\b")
TRADING_SUPPORT = F(r"\btrading\s+(operations|ops|support|systems?|technolog\w*|platform|infrastructure|"
                    r"engineer\w*|developer|compliance|surveillance|risk|controller|accountant|services|"
                    r"applications?|data)\b|\b(engineer|engineering|developer|software|sre|devops)\b")

COMMODITY = F(r"\b(commodit\w*|oil|crude|gasoline|diesel|distillates?|naphtha|fuel oil|bunkers?|bunkering|jet fuel|"
              r"lng|lpg|ngls?|natural gas|gas|power|electricity|energy|renewables?|ppa|emissions?|carbon|"
              r"environmental products|metals?|copper|alumini?um|zinc|nickel|cobalt|lithium|iron ore|steel|coal|"
              r"dry bulk|agri\w*|grains?|wheat|corn|soy\w*|oilseeds?|vegetable oils?|sugar|coffee|cocoa|cotton|"
              r"softs|freight|tankers?|shipping|supply,?\s*(&|and)\s*trading|biofuels?|ethanol|weather)\b")
# Sales & trading divisions, used only when the title itself says nothing ("Analyst", dept "Global Markets").
MARKETS_DEPT = F(r"\b(global markets|capital markets|markets|fixed income|equities|ficc|rates|fx|foreign exchange|"
                 r"derivatives)\b")
# Words that tie a support role (risk, operations, analysis) to a trading desk.
TRADING_CTX = F(r"\b(trad(e|er|ers|ing)|markets?|desk|origination|scheduler|scheduling|chartering|freight|"
                r"shipping|supply|front office|middle office)\b")
RESEARCH_WORD = F(r"\bresearch(er|ers)?\b")
TECH_WORDS = F(r"\b(software|engineering|engineer|developer|devops|sre)\b")
NOT_COMMODITY = F(r"\bpower\s*(bi|shell|point|apps?|platform|automate)\b|\bpowerbi\b|\bpowershell\b")

SENIORITY_RULES = [
    ("intern", F(r"\b(intern|interns|internship|internships|summer (analyst|associate|intern|program\w*)|"
                 r"off[- ]cycle|(industrial|work|summer|year[- ]long|sandwich) placement|"
                 r"placement (year|student|programme|program)|year in industry|stagiaire|werkstudent|"
                 r"working student|student|praktikum|insight (week|program\w*|day)|spring (week|insight\w*)|co-?op)\b")),
    ("executive", F(r"\b(managing director|managing partner|general partner|head of|global head|chief|cio|cto|"
                    r"ceo|cfo|coo|(?<!vice )president|director)\b")),
    ("lead", F(r"\b(lead|principal|staff (software|data|machine learning|ml|ai|engineer|scientist|researcher|"
               r"quant\w*))\b")),
    ("senior", F(r"\b(senior|sr|vice president|vp|svp)\b")),
    ("entry", F(r"\b(graduate|grad|new grad|campus|entry[- ]level|junior|jr|apprentice\w*|trainee|rotational|"
                r"early careers?|university (graduate|grad|hire|program\w*)|undergraduate|fresher|analyst|assistant)\b")),
    ("mid", F(r"\b(associate|assistant vice president|avp|experienced|specialist|manager|engineer|developer|trader|"
              r"researcher|scientist|strategist|structurer|banker|economist|scheduler|originator|quant\w*)\b")),
]


def classify(title: str, department: str = "") -> dict:
    t = re.sub(r"\s+", " ", title or "").strip()
    d = re.sub(r"\s+", " ", department or "").strip()

    family = None
    for fam, rx in FAMILY_RULES:
        if rx.search(t):
            family = fam
            break
    if family == "corporate" and TECH_WORDS.search(t):
        # "Compliance - Data Engineering", "Software Engineer - Financial Planning": an engineering role
        family = next((f for f, rx in FAMILY_RULES if f not in ("corporate",) and rx.search(t)), "software")
    if family is None and TRADING_WORD.search(t) and not TRADING_SUPPORT.search(t):
        family = "trading"
    if family is None and MARKETS_DEPT.search(t):
        family = "trading"          # "Global Markets Summer Analyst", "Fixed Income Analyst"
    if family is None and RESEARCH_WORD.search(t):
        family = "research"
    if family is None and d:  # fall back on the department ("Fixed Income Trading", "Technology"...)
        for fam, rx in FAMILY_RULES:
            if rx.search(d):
                family = fam
                break
        if family is None and ((TRADING_WORD.search(d) and not TRADING_SUPPORT.search(d)) or MARKETS_DEPT.search(d)):
            family = "trading"
    family = family or "other"
    # "Power Trading Analyst", "Analytics - Trading": the trading desk wins over generic buckets
    if family in ("data", "operations", "other") and TRADING_WORD.search(t) and not TRADING_SUPPORT.search(t):
        family = "trading"

    seniority = "unknown"
    for lvl, rx in SENIORITY_RULES:
        if rx.search(t):
            seniority = lvl
            break
    if re.search(r"\b(associate director|assistant director)\b", t, re.I):
        seniority = "senior"
    elif re.search(r"\b(assistant vice president|avp)\b", t, re.I):
        seniority = "mid"

    blob = NOT_COMMODITY.sub(" ", f"{t} {d}")
    return {"family": family, "seniority": seniority, "commodity": bool(COMMODITY.search(blob)),
            "trading_ctx": bool(TRADING_CTX.search(f"{t} {d}"))}


QUANT_STRICT = {"quant_research", "quant_trading", "quant_dev"}
DESK_FAMILIES = {"trading", "structuring", "quant_research", "quant_trading", "quant_dev"}
SUPPORT_FAMILIES = {"sales", "research", "risk"}
# Companies whose whole business is commodities: a trading-desk role there is a commodity role
# even when the title does not name the commodity ("Trading Analyst", "Scheduler").
COMMODITY_NATIVE = {"trading_house", "agri", "energy_trader", "oil_major", "fund"}


def relevant(sector: str, cls: dict, company: dict | None = None) -> bool:
    """Is a role of this class relevant to the sector at a *diversified* employer?"""
    if sector == "commodities":
        native = ((company or {}).get("sectors") or {}).get("commodities") in COMMODITY_NATIVE
        fam, commodity, ctx = cls["family"], cls["commodity"], cls.get("trading_ctx", False)
        if fam in DESK_FAMILIES:
            return commodity or native
        if fam == "operations":          # schedulers, chartering, trade support - not plant operations
            return ctx and (commodity or native)
        if fam in SUPPORT_FAMILIES:      # sales/origination, market analysis, risk
            return commodity or (native and ctx)
        return False
    if sector == "quant":
        return cls["family"] in QUANT_STRICT
    return cls["family"] in set(sectors()["sectors"][sector]["core_families"])


def job_sectors(company: dict, cls: dict) -> list[str]:
    secs = list((company.get("sectors") or {}).keys())
    if not secs:
        return []
    if company.get("role_filter", "all") == "all":
        return [secs[0]] + [s for s in secs[1:] if relevant(s, cls, company)]
    return [s for s in secs if relevant(s, cls, company)]
