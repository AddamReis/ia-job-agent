"""Resolução local de campos a partir do perfil — sem inventar dados."""
from __future__ import annotations

import calendar
import re

from ...core.config import Settings
from ...models.domain import CandidateProfile
from .field import FormField

_ENGLISH_YEARS = re.compile(
    r"\byears of (?:relevant )?experience\b|\byears experience\b", re.IGNORECASE
)
# Perguntas "at least 3 years?" são sim/não; o número do perfil não é valor de
# radio (todos os radios do grupo têm value="on"). A resposta é derivada do
# proprio perfil, sem inventar evidência humana.
_YEARS_THRESHOLD = re.compile(
    r"(?P<operator>at least|minimum|min\.?|more than|over|>=|>)\s*(?P<limit>\d{1,2})"
    r"|(?P<plus>\d{1,2})\s*(?:\+|\bor more\b)",
    re.IGNORECASE,
)
_THRESHOLD_QUESTION = re.compile(
    r"at least|minimum|min\.?|more than|over|>=|>|\d{1,2}\s*(?:\+|\bor more\b)",
    re.IGNORECASE,
)
_COUNTRY_ALIASES = {
    "brasil": "Brazil",
    "estados unidos": "United States",
    "eua": "United States",
}

_LOCAL_RULES: list[tuple[str, str, str]] = [
    (r"\bemail\b|e-mail", "personal.email", "profile.personal.email"),
    (r"\bfirst name\b|\bnome\b.*\bprimeiro\b", "personal.first_name", "profile.personal.first_name"),
    (r"\blast name\b|\bsobrenome\b", "personal.last_name", "profile.personal.last_name"),
    (r"\bphone\b|\btelefone\b|\bcelular\b", "personal.phone_display", "profile.personal.phone"),
    (r"\blinkedin\b", "personal.linkedin", "profile.personal.linkedin"),
    (r"\bgithub\b", "personal.github", "profile.personal.github"),
    (r"\bcity\b|\bcidade\b", "location.city", "profile.personal.location"),
    (r"\bcountry\b|\bpa[ií]s\b", "location.country", "profile.personal.location"),
    (r"\bcurrent company\b|\bempresa atual\b", "current_company", "profile.current_company"),
    (r"\bcurrent title\b|\bcargo atual\b", "current_title", "profile.current_title"),
    (r"\bexperience years\b|\banos de experi", "years_experience", "profile.years_experience"),
]

_GENDER_FIELD = re.compile(r"gender|genero|g nero|sexo", re.IGNORECASE)
_BIRTH_FULL_FIELD = re.compile(
    r"date of birth|birth date|birthday|data de nascimento|nascimento", re.IGNORECASE
)
_BIRTH_MONTH_FIELD = re.compile(r"^\s*month\s*$", re.IGNORECASE)
_BIRTH_DAY_FIELD = re.compile(r"^\s*day\s*$", re.IGNORECASE)
_BIRTH_YEAR_FIELD = re.compile(r"^\s*year\s*$", re.IGNORECASE)

_SENSITIVE = re.compile(
    # Gênero e data de nascimento são dados pessoais sensíveis: o agente não os
    # infere do currículo nem pede ao LLM que os invente.
    r"gender|genero|g nero|sexo|date of birth|birth date|birthday|data de nascimento|"
    r"nascimento|^\s*month\s*$|^\s*day\s*$|^\s*year\s*$|"
    r"termos|privacidade|politica|autorizacao|trabalho|visto|sponsorship|"
    r"authorized to work|work authorization|right to work|visa sponsorship|"
    r"security clearance|"
    r"sal[aá]rio|salary|csalary|salarial|pretens[aã]o|contrato|legal|compromisso|"
    r"hourly rate|per hour|day rate|daily rate|annual salary|annual compensation|"
    r"pay expectation|expected pay|compensation expectation|"
    r"mfa|captcha|senha|password",
    re.IGNORECASE,
)

_SALARY_FIELD = re.compile(
    r"desired (?:gross |net )?salary|gross salary|net salary|"
    r"sal[aá]rio deseado|salario deseado|csalary|"
    r"salary expectation|expected salary|pretens[aã]o salarial|"
    r"expectativa salarial|sal[aá]rio pretendido|salarial|remunera[cç][aã]o|"
    r"compensation expectation",
    re.IGNORECASE,
)

# O perfil traz um valor mensal (USD 3500). Perguntas por hora/dia/ano exigem
# conversão, que o agente não faz: sem uma resposta humana específica, o campo
# vira ação humana em vez de um número inventado.
_SALARY_PERIOD_FIELD = re.compile(
    r"hourly|per hour|/\s*hour|an hour|day rate|daily rate|per day|"
    r"weekly|per week|annual|per year|yearly|"
    r"por hora|di[aá]ri[ao]|por dia|por ano|anual|semanal|por semana",
    re.IGNORECASE,
)
_SALARY_MONEY_FIELD = re.compile(
    r"sal[áa]rio|salary|compensation|remunera|pay|rate|d[óo]lar|usd|"
    r"currency|moeda|r\$|€|eur",
    re.IGNORECASE,
)
# O valor do perfil é USD mensal. Perguntar "na sua moeda local" exige um valor
# em BRL (ou outra moeda), que não pode ser inferido nem convertido.
_SALARY_LOCAL_CURRENCY = re.compile(
    r"local currency|moeda local|na sua moeda|in brl|em reais|"
    r"\bbrl\b|r\$|\beur\b|€|\bgbp\b|£",
    re.IGNORECASE,
)
_NUMERIC_MONEY = re.compile(r"^[$€£]?\s*\d[\d.,\s]*$")

# Perguntas de anos por tecnologia/atividade específica. O perfil só prova as
# tecnologias que estão em skills/experiências; sem essa evidência o campo não
# pode cair no LLM (que já respondeu "7" para Blazor/UI-UX em formulários reais).
_YEARS_WITH_SUBJECT = re.compile(
    r"years?\s+of\s+(?:professional\s+|relevant\s+|hands[\s-]?on\s+)?experience\s+"
    r"(?:do\s+you\s+have|have\s+you\s+had|you\s+have)?\s*"
    r"(?P<prep>working\s+with|with|in|using|on|as|integrating)\s+"
    r"(?P<subject>[^?*]+)",
    re.IGNORECASE,
)
# Forma invertida: "years of UI/UX flow design experience".
_YEARS_SUBJECT_BEFORE = re.compile(
    r"years?\s+of\s+(?P<subject>[a-z0-9#./+\- ]+?)\s+experience\b",
    re.IGNORECASE,
)
_YEARS_GENERIC = re.compile(
    r"years?\s+of\s+(?:it\s+|ti\s+|professional\s+|relevant\s+|hands[\s-]?on\s+)*experience\b",
    re.IGNORECASE,
)
_EXPERIENCE_LEVEL_FIELD = re.compile(
    r"level\s+of\s+(?:professional\s+)?experience\s+(?:as|with|in)\s+",
    re.IGNORECASE,
)
_YEARS_SUBJECT_STOPWORDS = {
    "a", "an", "the", "of", "in", "into", "with", "working", "professional",
    "relevant", "hands", "hand", "it", "ti",
    "experience", "years", "as", "on", "integrating", "applications",
    "application", "integration", "flow", "developer", "development",
    "engineer", "engineering", "role", "position", "level", "technologies",
    "technology", "tools", "using", "use", "your", "you", "have", "do",
    "how", "many", "what", "end",
}
_YEARS_SUBJECT_ALIASES = {
    "csharp": ("c#", "csharp"),
    "net": (".net", "dotnet", "asp.net"),
    "dotnet": (".net", "asp.net"),
    "asp": ("asp.net",),
    "rest": ("rest", "restful", "api"),
    "restful": ("rest", "restful", "api"),
    "api": ("api", "rest", "restful"),
    "apis": ("api", "rest", "restful"),
    "frontend": ("frontend", "react", "angular", "ionic", "capacitor"),
    "front": ("frontend", "react", "angular", "ionic", "capacitor"),
    "ui": ("ui", "ux", "design"),
    "ux": ("ui", "ux", "design"),
    "blazor": ("blazor",),
    "sql": ("sql",),
    "server": ("server", "sql server"),
}


def _experience_evidence_text(profile: CandidateProfile) -> str:
    """Texto pesquisável com o que o perfil realmente comprova."""
    partes = list(profile.all_technologies())
    partes.extend(str(grupo) for grupo in (profile.skills or {}))
    for exp in profile.experiences:
        partes.append(exp.title)
        partes.extend(str(tech) for tech in (exp.technologies or []))
    partes.extend(cert.name for cert in profile.certifications)
    partes.append(profile.current_title)
    texto = " ".join(partes).casefold()
    return texto.replace("front-end", "frontend").replace("front end", "frontend")


def _years_subject_tokens(subject: str) -> list[str]:
    texto = str(subject or "").casefold()
    texto = texto.replace("front-end", "frontend").replace("front end", "frontend")
    texto = texto.replace("ui/ux", "ui ux").replace("c#", " csharp ")
    texto = re.sub(r"[^a-z0-9.+#]+", " ", texto)
    tokens: list[str] = []
    for bruto in texto.split():
        token = bruto.strip(".")
        if token in _YEARS_SUBJECT_STOPWORDS:
            continue
        if len(token) < 2:
            continue
        tokens.append(token)
    return tokens


def _years_experience_evidence(
    field: FormField, profile: CandidateProfile, pergunta: str
) -> tuple[str, str, bool, str] | None:
    """Responde anos/nível só com evidência da tecnologia citada.

    ``None`` significa "não é uma pergunta de anos/nível deste tipo" e deixa o
    fluxo normal seguir. Uma tupla sempre encerra a resolução local.
    """
    if _EXPERIENCE_LEVEL_FIELD.search(pergunta):
        return ("", "politica:nivel_experiencia", True, "experience")

    alvo = _YEARS_WITH_SUBJECT.search(pergunta)
    if alvo is not None:
        subject = str(alvo.group("subject") or "")
        prep = str(alvo.group("prep") or "").casefold()
    else:
        antes = _YEARS_SUBJECT_BEFORE.search(pergunta)
        subject = str(antes.group("subject") or "") if antes else ""
        prep = "with"
        # "years of professional experience" cai no genérico, não é assunto.
        if subject and not _years_subject_tokens(subject):
            subject = ""
    subject = " ".join(subject.split())

    if not subject:
        if _YEARS_GENERIC.search(pergunta):
            if _THRESHOLD_QUESTION.search(pergunta):
                resposta = _years_threshold_answer(field, profile, pergunta)
                if resposta is not None:
                    return (resposta[0], resposta[1], False, "general")
            anos = int(profile.years_experience or 0)
            if anos <= 0:
                return ("", "politica:experiencia_sem_evidencia", True, "experience")
            return (str(anos), "profile.years_experience", False, "general")
        return None
    evidencia = _experience_evidence_text(profile)
    titulos = " ".join(
        [exp.title for exp in profile.experiences] + [profile.current_title]
    ).casefold()

    if prep.startswith("as"):
        # Cargo/role: "Frontend Developer" não está no histórico (o perfil é
        # backend/fullstack), então exige decisão humana mesmo que o perfil
        # liste frameworks de front-end como skill.
        papel = re.sub(r"^(?:a|an|the)\s+", "", subject.casefold()).strip()
        if not papel or "frontend" in papel or "front end" in papel:
            return ("", "politica:experiencia_sem_evidencia", True, "experience")
        if papel in titulos:
            anos = int(profile.years_experience or 0)
            if anos > 0:
                return (str(anos), "profile.years_experience", False, "general")
        tokens_papel = _years_subject_tokens(papel)
        if not tokens_papel or not all(
            any(alias in evidencia for alias in _YEARS_SUBJECT_ALIASES.get(token, (token,)))
            for token in tokens_papel
        ):
            return ("", "politica:experiencia_sem_evidencia", True, "experience")
        anos = int(profile.years_experience or 0)
        if anos <= 0:
            return ("", "politica:experiencia_sem_evidencia", True, "experience")
        if _THRESHOLD_QUESTION.search(pergunta):
            resposta = _years_threshold_answer(field, profile, pergunta)
            if resposta is not None:
                return (resposta[0], resposta[1], False, "general")
        return (str(anos), "profile.years_experience", False, "general")

    tokens = _years_subject_tokens(subject)
    if not tokens:
        return None
    for token in tokens:
        aliases = _YEARS_SUBJECT_ALIASES.get(token, (token,))
        if not any(alias in evidencia for alias in aliases):
            return ("", "politica:experiencia_sem_evidencia", True, "experience")

    # Anos integrando REST/API no front-end é uma experiência composta: ter as
    # duas tecnologias no perfil não prova os anos dessa combinação específica.
    if any(token in {"rest", "restful", "api", "apis"} for token in tokens) and any(
        token in {"frontend", "front", "ui", "ux"} for token in tokens
    ):
        return ("", "politica:experiencia_sem_evidencia", True, "experience")

    if any(token in {"csharp", "net", "dotnet", "asp"} for token in tokens):
        anos = int(profile.years_csharp or profile.years_experience or 0)
    else:
        anos = int(profile.years_experience or 0)
    if anos <= 0:
        return ("", "politica:experiencia_sem_evidencia", True, "experience")
    if _THRESHOLD_QUESTION.search(pergunta):
        resposta = _years_threshold_answer(field, profile, pergunta)
        if resposta is not None:
            return (resposta[0], resposta[1], False, "general")
    return (str(anos), "profile.years_experience", False, "general")


# Perguntas demográficas não precisam de dado do perfil quando o próprio portal
# oferece uma opção de não responder: escolher essa opção não divulga nada.
_DEMOGRAPHIC_FIELD = re.compile(
    r"race|racial|ethnic|veteran|disabil|defici[eê]ncia|lgbtqiapn|"
    r"sexual orientation|gender identity",
    re.IGNORECASE,
)
_OPT_OUT_OPTION = re.compile(
    r"don't wish to (?:answer|self.identify)|"
    r"do not wish to (?:answer|self.identify)|"
    r"prefer not to (?:say|answer|self.identify)|"
    r"prefiro n[aã]o responder|prefiro n[aã]o se identificar|"
    r"n[aã]o desejo responder|"
    r"choose not to self.identify|escolho n[aã]o se identificar",
    re.IGNORECASE,
)

_AVAILABILITY_FIELD = re.compile(
    r"disponibilidade|availability|when (?:can|could) you (?:start|begin)|"
    r"how soon|notice period|prazo para (?:iniciar|come[cç]ar)|quando pode come[cç]ar",
    re.IGNORECASE,
)
_IMMEDIATE_ANSWER = re.compile(
    r"imediata|imediato|immediately|immediate|asap|as soon as possible|"
    r"\bnow\b|dispon[ií]vel",
    re.IGNORECASE,
)
_DURATION_OPTION = re.compile(
    r"(?P<min>\d{1,2})(?:\s*[-–+]\s*(?P<max>\d{1,2}))?\s*"
    r"(?P<unit>weeks?|months?|days?|semanas?|m[eê]s|meses|dias?)",
    re.IGNORECASE,
)
# Opções de prazo renderizadas como texto corrido (Ashby): cada radio é um
# campo separado, mas o texto vizinho traz o grupo inteiro.
_NOTICE_OPTION = re.compile(
    r"(?:\bup to\b|\bwithin\b|\bless than\b)?\s*"
    r"\d{1,2}(?:\s*[-–+]\s*\d{1,2})?\s*"
    r"(?:weeks?|months?|days?|semanas?|m[eê]s|meses|dias?)"
    r"|\bimmediately\b|\basap\b|\bright now\b",
    re.IGNORECASE,
)
_URL_OR_FILE = re.compile(r"https?://|www\.|\.pdf\b|\.docx?\b|[\\/]", re.IGNORECASE)


def _norm_choice(texto: object) -> str:
    return re.sub(r"\W+", " ", str(texto or "")).strip().lower()


def _choice_options(field: FormField) -> list[str]:
    """Opções realmente visíveis para o campo de escolha.

    Formulários Ashby expõem ``options=[]`` e um radio por campo; o rótulo é a
    opção daquele radio e o ``nearby_text`` contém o grupo inteiro. As opções
    extraídas daí são usadas apenas para traduzir a resposta humana para um
    rótulo do portal — nunca para inventar uma resposta.
    """
    opcoes = [str(item).strip() for item in field.options if str(item).strip()]
    rotulo = str(field.label or "").strip()
    if rotulo and rotulo not in opcoes:
        opcoes.append(rotulo)
    contexto = " ".join(str(field.nearby_text or "").split())
    for encontrado in _NOTICE_OPTION.finditer(contexto):
        texto = encontrado.group(0).strip()
        if texto not in opcoes:
            opcoes.append(texto)
    return opcoes


def _choice_matches(valor: object, opcoes: list[str]) -> bool:
    alvo = _norm_choice(valor)
    if not alvo:
        return False
    for opcao in opcoes:
        rotulo = _norm_choice(opcao)
        if rotulo and (alvo == rotulo or alvo in rotulo or rotulo in alvo):
            return True
    return False


def _shortest_notice(opcoes: list[str]) -> tuple[str, str] | None:
    """Menor prazo oferecido pelo portal, sem inventar opção."""
    fator = {"week": 7, "weeks": 7, "month": 30, "months": 30, "day": 1, "days": 1}
    classificadas: list[tuple[int, str]] = []
    for opcao in opcoes:
        menor = None
        for encontrado in _DURATION_OPTION.finditer(opcao):
            unidade = encontrado.group("unit").lower()
            dias = int(encontrado.group("min")) * fator.get(unidade, 7)
            menor = dias if menor is None else min(menor, dias)
        if menor is not None:
            classificadas.append((menor, opcao))
    if classificadas:
        classificadas.sort(key=lambda item: (item[0], len(item[1])))
        return (
            classificadas[0][1],
            "profile.expectations.availability:opcao_mais_proxima",
        )
    proximas = [opcao for opcao in opcoes if re.search(r"soon|asap|available|now", opcao, re.I)]
    if proximas:
        return (
            min(proximas, key=len),
            "profile.expectations.availability:opcao_mais_proxima",
        )
    return None


def _get_path(profile: CandidateProfile, path: str) -> object:
    current: object = profile
    for part in path.split("."):
        if current is None:
            return None
        current = getattr(current, part, None)
    return current


def _location_part(profile: CandidateProfile, parte: str) -> str:
    """Cidade/estado/país vêm de ``personal.location``, único campo de endereço."""
    raw = str(_get_path(profile, "personal.location") or "")
    partes = [item.strip() for item in raw.split(",") if item.strip()]
    if not partes:
        return ""
    if parte == "city":
        return partes[0]
    if parte == "state":
        return partes[1] if len(partes) > 1 else ""
    if parte == "country":
        return partes[-1]
    return ""


def _birth_part(profile: CandidateProfile, parte: str) -> str:
    """Deriva mês/dia/ano de ``personal.birth_date`` quando não há campo explícito."""
    raw = str(_get_path(profile, "personal.birth_date") or "")
    match = re.match(r"^(\d{4})-(\d{2})-(\d{2})", raw)
    if not match:
        return ""
    ano, mes, dia = match.groups()
    if parte == "month":
        try:
            return calendar.month_name[int(mes)]
        except (ValueError, IndexError):
            return ""
    if parte == "day":
        return str(int(dia))
    if parte == "year":
        return ano
    return ""


def _years_threshold_answer(
    field: FormField, profile: CandidateProfile, context: str
) -> tuple[str, str] | None:
    """Converte anos do perfil em sim/não para perguntas com limite.

    "Do you have at least 3 years...?" é uma pergunta binária: enviar ``7``
    como valor de rádio é impreciso (o grupo costuma ter ``value="on"``). A
    comparação usa somente o número já persistido no perfil e o limite escrito
    na própria pergunta — nenhuma resposta é inventada.
    """
    if field.field_type not in {"radio", "checkbox"}:
        return None
    if not (
        _ENGLISH_YEARS.search(context)
        or re.search(r"experience years|anos de experi", context, re.IGNORECASE)
    ):
        return None
    if not _THRESHOLD_QUESTION.search(context):
        return None
    match = _YEARS_THRESHOLD.search(context)
    if not match:
        return None
    limite_raw = match.group("limit") or match.group("plus")
    if not limite_raw:
        return None
    atual = _get_path(profile, "years_experience")
    try:
        anos = int(atual)
        limite = int(limite_raw)
    except (TypeError, ValueError):
        return None
    operador = (match.group("operator") or "").lower()
    estrito = (
        operador.startswith("more than")
        or operador.startswith("over")
        or operador == ">"
    )
    aprovado = anos > limite if estrito else anos >= limite
    rotulo = "Yes" if aprovado else "No"
    for opcao in field.options:
        texto = str(opcao or "").strip()
        if aprovado and re.fullmatch(r"yes|sim|true", texto, re.IGNORECASE):
            return texto, "profile.years_experience:threshold"
        if not aprovado and re.fullmatch(r"no|n[aã]o|false", texto, re.IGNORECASE):
            return texto, "profile.years_experience:threshold"
    return rotulo, "profile.years_experience:threshold"


def human_evidence(profile: CandidateProfile, text: str) -> str:
    """Resposta cadastrada explicitamente pelo operador para tema sensível.

    Diferente de uma autorização genérica, cada regra traz o texto que o portal
    pergunta e o valor decidido pelo humano. Nunca é inferida pelo LLM.
    """
    contexto = " ".join(str(text or "").split()).lower()
    for regra in getattr(profile, "answer_rules", []) or []:
        if str(getattr(regra, "category", "")) != "human_evidence":
            continue
        try:
            if re.search(str(regra.match), contexto, re.I):
                return str(regra.value)
        except re.error:
            continue
    return ""


def _sensitive_evidence(
    field: FormField, profile: CandidateProfile
) -> tuple[str, str] | None:
    """Só aceita dado sensível se houver evidência explícita no perfil/portal.

    <<<origem>> é sempre verificável: perfil preenchido pelo operador ou opção
    do próprio formulário para não responder. Nunca há inferência por LLM.
    """
    signature = field.signature()
    rotulo = " ".join(str(field.nearby_text or "").split()).lower()
    pergunta = re.split(r"[?]", rotulo, maxsplit=1)[0]
    contexto = f"{signature} {rotulo}".lower()
    # Salário é sensível, mas só quando é a pergunta do campo. Uma pergunta
    # vizinha sobre anos de experiência não pode sequestrar a resposta.
    if _SALARY_FIELD.search(pergunta) or _SALARY_FIELD.search(signature):
        valor = profile.expectations.get("salary") or profile.expectations.get("salario")
        if valor not in (None, ""):
            return (str(valor), "profile.expectations.salary")
        return None

    if _GENDER_FIELD.search(contexto):
        caminho, origem = "personal.gender", "profile.personal.gender"
    elif _BIRTH_FULL_FIELD.search(contexto):
        caminho, origem = "personal.birth_date", "profile.personal.birth_date"
    elif _BIRTH_MONTH_FIELD.search(contexto):
        caminho, origem = "personal.birth_month", "profile.personal.birth_month"
    elif _BIRTH_DAY_FIELD.search(contexto):
        caminho, origem = "personal.birth_day", "profile.personal.birth_day"
    elif _BIRTH_YEAR_FIELD.search(contexto):
        caminho, origem = "personal.birth_year", "profile.personal.birth_year"
    else:
        caminho, origem = "", ""

    valor = _get_path(profile, caminho) if caminho else None
    if valor in (None, "") and caminho:
        parte = caminho.rsplit(".", 1)[-1].removeprefix("birth_")
        valor = _birth_part(profile, parte)
    if valor not in (None, ""):
        return (str(valor), origem)

    # Sem dado no perfil: a única resposta segura é a opção do próprio portal
    # de não responder. Ela não inventa nem divulga dado sensível.
    opcoes = list(field.options) or [field.label]
    for opcao in opcoes:
        if _OPT_OUT_OPTION.search(str(opcao)):
            return (str(opcao), "portal:opcao_nao_responder")
    return None


def _availability_choice(
    field: FormField, profile: CandidateProfile
) -> tuple[str, str] | None:
    """Escolhe a opção disponível mais próxima da disponibilidade do perfil.

    A resposta original continua sendo a cadastrada pelo operador; apenas a
    tradução para o rótulo do portal é automática. Quando o perfil diz
    "Imediata", a opção mais curta de prazo é a mais fiel ao interesse imediato.
    """
    if field.field_type not in {"radio", "select", "checkbox"}:
        return None
    opcoes = _choice_options(field)
    if not opcoes:
        return None
    contexto = " ".join(
        filter(None, [str(field.label or ""), str(field.nearby_text or "")])
    )
    if not _AVAILABILITY_FIELD.search(contexto):
        return None
    disponibilidade = str(profile.expectations.get("availability") or "").strip()
    if not disponibilidade:
        return None

    for opcao in opcoes:
        if _IMMEDIATE_ANSWER.search(disponibilidade) and _IMMEDIATE_ANSWER.search(opcao):
            return (opcao, "profile.expectations.availability:opcao_imediata")

    if not _IMMEDIATE_ANSWER.search(disponibilidade):
        return None

    if len(opcoes) == 1:
        # Cada radio é um campo: só a opção de menor prazo deve ser marcada.
        if re.search(
            r"up to 4 weeks|within 4 weeks|4 weeks or less|up to 1 month|"
            r"1 month or less|\bnow\b",
            opcoes[0],
            re.I,
        ):
            return (
                opcoes[0],
                "profile.expectations.availability:opcao_mais_proxima",
            )
        return None

    # Nenhum prazo é inventado: todas as opções vêm do próprio portal.
    return _shortest_notice(opcoes)


def _choice_from_answer_rules(
    field: FormField, profile: CandidateProfile, settings: Settings
) -> tuple[str, str, bool, str] | None:
    """Para campos de escolha, usa a regra humana e casa com um rótulo visível.

    Sem isso, um campo "How did you hear about us?" com opção "Social media
    (LinkedIn, ...)" é sequestrado pela regra genérica de URL do LinkedIn e o
    rádio fica sem correspondência.
    """
    if field.field_type not in {"radio", "select", "checkbox"}:
        return None
    opcoes = _choice_options(field)
    if not opcoes:
        return None
    contexto = " ".join(
        filter(None, [field.signature(), str(field.nearby_text or "")])
    ).lower()
    for regra in profile.answer_rules:
        if not re.search(str(regra.match), contexto, re.I):
            continue
        categoria = str(getattr(regra, "category", "") or "general")
        if (
            getattr(regra, "requires_human", False)
            or categoria in _SENSITIVE_CATEGORIES
            or categoria in settings.approval.always_human
        ):
            return ("", f"rule:{categoria}", True, categoria)
        valor = str(regra.value)
        if _choice_matches(valor, opcoes):
            # Devolver a opção visível casa com o rótulo que o radio realmente
            # apresenta (ex.: "Social media (LinkedIn, ...)").
            for opcao in opcoes:
                if _choice_matches(valor, [opcao]):
                    return (opcao, "profile.answer_rules:opcao_visivel", False, categoria)
        # Nunca devolver URL/caminho como se fosse opção de radio. Termos curtos
        # da própria regra (ex.: "LinkedIn") são seguros: o preenchimento procura
        # esse texto no grupo inteiro e marca o radio correspondente.
        if _URL_OR_FILE.search(valor) or len(valor) > 80:
            return ("", "sem_evidencia:opcao_visivel", True, "unknown")
        return (valor, "profile.answer_rules", False, categoria)
    return None


def _resolve_local_impl(
    field: FormField, profile: CandidateProfile, settings: Settings
) -> tuple[str, str, bool, str]:
    """Retorna (valor, origem, precisa_humano, categoria)."""
    signature = field.signature()
    rotulo_renderizado = " ".join(str(field.nearby_text or "").split()).lower()
    pergunta = re.split(r"[?]", rotulo_renderizado, maxsplit=1)[0]
    contexto = f"{signature} {rotulo_renderizado}".lower()
    contexto_anos = f"{signature} {pergunta}"

    # Salário com período ou moeda diferente do valor mensal em USD do perfil:
    # "3500" não vira hora, dia, ano nem BRL sem uma resposta humana específica.
    # Respostas textuais como "A combinar" continuam seguras em qualquer moeda.
    if _SALARY_MONEY_FIELD.search(pergunta) and (
        _SALARY_PERIOD_FIELD.search(pergunta)
        or _SALARY_LOCAL_CURRENCY.search(pergunta)
    ):
        evidencia_salarial = human_evidence(profile, contexto)
        if evidencia_salarial and not _NUMERIC_MONEY.fullmatch(evidencia_salarial.strip()):
            return (evidencia_salarial, "profile.human_evidence", False, "general")
        valor_perfil = str(
            profile.expectations.get("salary")
            or profile.expectations.get("salario")
            or ""
        ).strip()
        if valor_perfil and not _NUMERIC_MONEY.fullmatch(valor_perfil):
            return (valor_perfil, "profile.expectations.salary", False, "general")
        origem_salarial = (
            "politica:salario_moeda_local"
            if _SALARY_LOCAL_CURRENCY.search(pergunta)
            else "politica:salario_por_periodo"
        )
        return ("", origem_salarial, True, "salary_expectation")

    evidencia_humana = human_evidence(profile, contexto)
    if evidencia_humana:
        return (evidencia_humana, "profile.human_evidence", False, "general")
    evidencia_anos = _years_experience_evidence(field, profile, pergunta)
    if evidencia_anos is not None:
        return evidencia_anos
    if (
        _SENSITIVE.search(signature)
        or _SENSITIVE.search(pergunta)
        or _GENDER_FIELD.search(pergunta)
        or _BIRTH_FULL_FIELD.search(pergunta)
        or _BIRTH_MONTH_FIELD.search(pergunta)
        or _BIRTH_DAY_FIELD.search(pergunta)
        or _BIRTH_YEAR_FIELD.search(pergunta)
        or _DEMOGRAPHIC_FIELD.search(signature)
        or _DEMOGRAPHIC_FIELD.search(pergunta)
    ):
        evidencia = _sensitive_evidence(field, profile)
        if evidencia is not None:
            valor, origem = evidencia
            return (valor, origem, False, "general")
        return ("", "politica:acao_sensivel", True, "sensitive")

    # Campos de escolha são resolvidos contra as próprias opções do portal antes
    # das regras genéricas (URL do LinkedIn, por exemplo, não é uma opção de
    # "como você soube da vaga").
    escolha = _availability_choice(field, profile)
    if escolha is not None:
        return (escolha[0], escolha[1], False, "general")
    regra_escolha = _choice_from_answer_rules(field, profile, settings)
    if regra_escolha is not None:
        return regra_escolha

    # A assinatura tem prioridade: rótulos like "Email*" vizinhos não podem
    # sequestrar um campo "Country". Só depois usamos o texto renderizado,
    # necessário quando o portal mostra placeholders ("Tony", "Answer").
    def _resolvido(path: str) -> str:
        value = (
            _location_part(profile, path.removeprefix("location."))
            if path.startswith("location.")
            else _get_path(profile, path)
        )
        if value in (None, ""):
            return ""
        if path == "location.country":
            valor = str(value).strip()
            return _COUNTRY_ALIASES.get(valor.lower(), valor)
        return str(value)

    for pattern, path, source in _LOCAL_RULES:
        if re.search(pattern, signature):
            if path == "years_experience":
                resposta = _years_threshold_answer(field, profile, contexto_anos)
                if resposta:
                    return (resposta[0], resposta[1], False, "general")
            value = _resolvido(path)
            if value:
                return (value, source, False, "general")

    # No texto renderizado só o início pertence ao campo; o restante pode ser
    # de irmãos. Casar no início evita que "Email*" vizinho resolva "Country".
    for pattern, path, source in _LOCAL_RULES:
        if re.match(rf"^\s*(?:{pattern})", rotulo_renderizado, re.IGNORECASE):
            if path == "years_experience":
                resposta = _years_threshold_answer(field, profile, contexto_anos)
                if resposta:
                    return (resposta[0], resposta[1], False, "general")
            value = _resolvido(path)
            if value:
                return (value, source, False, "general")

    if _ENGLISH_YEARS.search(pergunta):
        resposta = _years_threshold_answer(field, profile, contexto_anos)
        if resposta:
            return (resposta[0], resposta[1], False, "general")
        value = _get_path(profile, "years_experience")
        if value not in (None, ""):
            return (str(value), "profile.years_experience", False, "general")

    if re.search(r"\bcountry\b|\bpa[ií]s\b", rotulo_renderizado) and not re.search(
        r"country code|c\s*digo do pa\s*s|codigo do pais", signature
    ):
        cru = _location_part(profile, "country")
        desejado = _COUNTRY_ALIASES.get(cru.lower(), cru)
        if desejado:
            for option in field.options:
                if desejado.lower() in str(option).lower():
                    return (str(option), "profile.personal.country", False, "general")
            return (desejado, "profile.personal.country", False, "general")

    if re.search(r"c\s*digo do pa\s*s|country code|codigo do pais", signature):
        location = str(_get_path(profile, "personal.location") or "")
        country = location.split(",")[-1].strip().lower()
        for option in field.options:
            if country and country in option.lower():
                return (option, "profile.personal.location", False, "general")

    if re.search(r"technolog|tecnolog|skills|compet", signature):
        techs = sorted(profile.all_technologies())
        if techs:
            return (", ".join(techs), "profile.skills", False, "general")

    # Opções de currículo salvo aparecem como radios cujo rótulo é só o nome do
    # arquivo; nem sempre contêm "cv"/"resume" (ex.: "... Software Engineer.pdf").
    is_resume_option = re.search(r"resume|curriculo|curriculum", signature) or (
        field.field_type == "radio" and re.search(r"\b(pdf|docx?|doc)\b", signature)
    )
    if is_resume_option:
        return (profile.documents.get("resume", ""), "profile.documents.resume", False, "resume")

    for rule in profile.answer_rules:
        if re.search(rule.match, contexto, re.IGNORECASE):
            category = rule.category
            if (
                rule.requires_human
                or category in _SENSITIVE_CATEGORIES
                or category in settings.approval.always_human
            ):
                return ("", f"rule:{category}", True, category)
            return (str(rule.value), "profile.answer_rules", False, category)

    return ("", "sem_evidencia", True, "unknown")


def resolve_local(
    field: FormField, profile: CandidateProfile, settings: Settings
) -> tuple[str, str, bool, str]:
    """Barreira final: escolha só recebe valor que casa com opção visível.

    Regras genéricas como ``\\blinkedin\\b -> profile.personal.linkedin`` não
    podem transformar a URL do perfil na resposta de "como você soube da vaga";
    e "Imediata" precisa virar o menor prazo oferecido pelo portal.
    """
    resultado = _resolve_local_impl(field, profile, settings)
    if field.field_type not in {"radio", "select", "checkbox"}:
        return resultado
    valor, origem, precisa_humano, categoria = resultado
    if not valor or precisa_humano:
        return resultado
    # Upload de CV usa o caminho do arquivo como valor do radio; checkbox de
    # aceite usa booleano. Nenhum dos dois é uma opção de texto do portal.
    if origem == "profile.documents.resume" or categoria == "resume":
        return resultado
    if field.field_type == "checkbox" and _norm_choice(valor) in {
        "true", "false", "sim", "não", "nao", "yes", "no", "1", "0",
    }:
        return resultado
    opcoes = _choice_options(field)
    if _choice_matches(valor, opcoes):
        return resultado

    if "linkedin" in _norm_choice(valor):
        visivel = next((o for o in opcoes if "linkedin" in _norm_choice(o)), "")
        if visivel:
            return (visivel, "profile.answer_rules:opcao_visivel", False, categoria)
    if _IMMEDIATE_ANSWER.search(valor):
        prazo = _shortest_notice(opcoes)
        if prazo is not None:
            return (prazo[0], prazo[1], False, categoria)

    # Valor cru sem opção correspondente não chega ao preenchimento do radio.
    return ("", "sem_evidencia:opcao_visivel", True, "unknown")


_SENSITIVE_CATEGORIES = {
    "legal", "work_authorization", "visa_sponsorship", "authentication",
    "captcha_mfa", "profile_changes", "salary_expectation", "sensitive",
}
