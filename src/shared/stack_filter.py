"""Pré-filtro determinístico de stack, sem LLM e sem rede.

Usado no discovery para descartar títulos claramente focados em Java,
FrontEnd ou Inteligência Artificial antes de buscar a descrição, e na
classificação para o veto de core. A presença de .NET/C# antes do sinal
concorrente protege a vaga: Java/Python/React/AI complementares em vaga .NET
ou full-stack .NET continuam elegíveis. Linguagens como Python/Java/JS/Go
que vêm antes de .NET no título ou no ``core_language`` são o core da vaga e
reprovam, sem depender do ``core_stack`` gerado pelo LLM.

No discovery a regra atua somente no TÍTULO, sinal mais forte da função. Na
classificação ela também consulta o ``core_language``; menções apenas na
descrição continuam sendo avaliadas como complemento, sem veto automático.
"""
from __future__ import annotations

import re

_DOTNET_RE = re.compile(r"\.net|dotnet|asp\.net|c\s*#|\bcsharp\b", re.I)
# \bjava\b não casa "JavaScript" (não há fronteira de palavra antes do 'S').
_JAVA_RE = re.compile(r"\bjava\b(?!script)", re.I)
_FRONTEND_RE = re.compile(
    r"\bfront[\s-]?end\b|\breact(?:\.?js)?\b|\bangular\b|\bvue(?:\.?js)?\b|"
    r"\bnext\.?js\b|\bnext\s*\+\s*(?:python|node|typescript|javascript|js|\.net|c#)|"
    r"\bui\s+(?:developer|engineer)\b",
    re.I,
)
_AI_RE = re.compile(
    r"\bartificial\s+intelligence\b|\bgen(?:erative)?\s*ai\b|\bgenai\b|"
    r"\bai\b|\bia\b|\bmachine\s+learning\b|\bml\b|\bllms?\b|"
    r"\bdeep\s+learning\b|\bdata\s+scientist\b|\bmlops\b",
    re.I,
)
# Linguagens que só podem ser aceitas como COMPLEMENTO em vaga C#/.NET.
# "java" não casa JavaScript; "js"/"ts" são tokens isolados para evitar
# confundir "Next.js" com JavaScript como core.
_NON_DOTNET_CORE_RE = re.compile(
    r"\bpython\b|\bjava\b(?!script)|\bjavascript\b|\bnode(?:\.?js)?\b|"
    r"\btypescript\b|\bkotlin\b|\bruby\b|\bphp\b|\brust\b|\bscala\b|"
    r"\bc\+\+\b|\bswift\b|\bgolang\b|\bgo\b|\bjs\b|\bts\b",
    re.I,
)


def mentions_dotnet(text: str) -> bool:
    return bool(_DOTNET_RE.search(text or ""))


def mentions_java(text: str) -> bool:
    return bool(_JAVA_RE.search(text or ""))


def mentions_frontend(text: str) -> bool:
    return bool(_FRONTEND_RE.search(text or ""))


def mentions_ai(text: str) -> bool:
    return bool(_AI_RE.search(text or ""))


def non_dotnet_core_signal(text: str) -> str | None:
    """Linguagem não-.NET que aparece ANTES de qualquer sinal .NET no texto.

    Usado só nos campos fortes (título e ``core_language``). Quando .NET vem
    primeiro, a outra linguagem é complemento e não gera veto: "Senior .NET
    Developer with Python integration" continua elegível. Quando não há .NET,
    "Full Stack Developer (Python)" reprova — mesmo que o LLM tenha colocado
    C# em ``core_stack``.
    """
    match = _NON_DOTNET_CORE_RE.search(text or "")
    if not match:
        return None
    dotnet = _DOTNET_RE.search(text or "")
    if dotnet is not None and dotnet.start() <= match.start():
        return None
    return match.group(0)


def is_ai_focused(text: str) -> bool:
    """AI é a função principal do texto, não um complemento citado depois de .NET.

    'AI Full-stack Engineer (Next + Python)' é focada em AI. Já
    'Senior .NET Engineer with AI integration' mantém .NET como core porque o
    sinal de .NET aparece primeiro.
    """
    ai = _AI_RE.search(text or "")
    if not ai:
        return False
    dotnet = _DOTNET_RE.search(text or "")
    return not (dotnet is not None and dotnet.start() < ai.start())


def is_off_stack_title(title: str) -> bool:
    """Título focado em Java/FrontEnd/AI sem .NET como core — descarte imediato.

    É um pré-filtro conservador: atua só no título, que é o sinal mais forte de
    foco da vaga. O restante continua sendo avaliado pela classificação com o
    cross-check semântico completo.
    """
    if not (title or "").strip():
        return False
    if is_ai_focused(title):
        return True
    if mentions_dotnet(title):
        return False
    return mentions_java(title) or mentions_frontend(title)
