"""Prompt de resposta usa a pergunta renderizada e as opções reais do portal."""
from src.core.config import Settings
from src.execution.forms.answers import AnswerResolver
from src.execution.forms.field import FormField
from src.llm.prompts import answer_messages
from src.models.domain import CandidateProfile
from src.models.schemas import AnswerDecision


class RouterCaptura:
    def __init__(self) -> None:
        self.messages: list[dict[str, str]] = []

    def structured(self, messages, schema):
        self.messages = list(messages)
        return AnswerDecision(
            value="Advanced", source="dgx", needs_human=False, reason="perfil C1"
        )


def test_answer_messages_inclui_opcoes_do_portal() -> None:
    mensagens = answer_messages(
        "What is your English proficiency level?",
        "{}",
        "combobox",
        options=["Advanced Low", "Advanced", "Native"],
    )
    conteudo = mensagens[1]["content"]
    assert "What is your English proficiency level?" in conteudo
    assert "- Advanced Low" in conteudo
    assert "- Native" in conteudo
    assert "escolha EXATAMENTE uma delas" in mensagens[0]["content"]


def test_resolver_usa_pergunta_renderizada_quando_rotulo_generico() -> None:
    router = RouterCaptura()
    resolver = AnswerResolver(CandidateProfile(), router, Settings())
    campo = FormField(
        label="Search",
        field_type="combobox",
        nearby_text="What is your English proficiency level?",
        options=["Advanced Low", "Advanced", "Native"],
    )
    decisao = resolver.resolve(campo)
    conteudo = router.messages[1]["content"]
    assert "What is your English proficiency level?" in conteudo
    assert "Pergunta: Search\n" not in conteudo
    assert "- Native" in conteudo
    assert decisao.value == "Advanced"
