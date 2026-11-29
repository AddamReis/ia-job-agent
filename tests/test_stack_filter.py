"""Pré-filtro determinístico de stack, compartilhado por discovery e classificação."""
from src.shared.stack_filter import (
    is_ai_focused,
    is_off_stack_title,
    mentions_ai,
    mentions_dotnet,
    mentions_frontend,
    mentions_java,
    non_dotnet_core_signal,
)


def test_java_is_not_confused_with_javascript() -> None:
    assert mentions_java("Senior Java Developer")
    assert mentions_java("Java 17 + Spring Boot")
    assert not mentions_java("Senior JavaScript Developer")
    assert not mentions_java("Node.js/TypeScript Engineer")


def test_frontend_signals() -> None:
    assert mentions_frontend("Frontend Developer")
    assert mentions_frontend("Front-end Engineer")
    assert mentions_frontend("ReactJS Developer")
    assert mentions_frontend("Senior Vue.js Developer")
    assert mentions_frontend("UI Engineer")
    assert mentions_frontend("Next + Python Developer")
    assert mentions_frontend("Next.js Developer")
    assert not mentions_frontend("Next generation platform engineer")
    assert not mentions_frontend(".NET Engineer")


def test_ai_signals() -> None:
    assert mentions_ai("AI Full-stack Engineer (Next + Python)")
    assert mentions_ai("Generative AI Engineer")
    assert mentions_ai("Machine Learning Engineer")
    assert mentions_ai("LLM Engineer")
    assert not mentions_ai("Senior .NET Engineer")


def test_focused_titles_are_off_stack() -> None:
    assert is_off_stack_title("Senior Java Developer")
    assert is_off_stack_title("Backend Java Engineer")
    assert is_off_stack_title("Senior Frontend Developer")
    assert is_off_stack_title("React Developer")
    assert is_off_stack_title("Angular Developer")
    assert is_off_stack_title("AI Full-stack Engineer (Next + Python) - Remote Work")
    assert is_off_stack_title("Machine Learning Engineer")
    assert is_off_stack_title("AI Engineer (.NET)")
    assert not is_off_stack_title("")
    assert not is_off_stack_title("Senior .NET Engineer")


def test_ai_is_focus_only_before_dotnet_in_the_title() -> None:
    """O que vem primeiro no título define a função principal."""
    assert is_ai_focused("AI Engineer (.NET)")
    assert not is_ai_focused("Senior .NET Engineer with AI integration")
    assert not is_off_stack_title("Full Stack .NET Developer with AI integration")


def test_dotnet_titles_are_protected() -> None:
    """Java/React complementares em vaga .NET não podem ser pré-descartados."""
    assert not is_off_stack_title(".NET Developer with Java integration")
    assert not is_off_stack_title("Senior .NET Developer, React front end")
    assert not is_off_stack_title("Full Stack Developer (ReactJS + .NET C# WebAPI)")
    assert not is_off_stack_title("C# Engineer with Vue.js")


def test_non_dotnet_core_signal_only_fires_before_dotnet() -> None:
    """Linguagem principal reprova; a mesma linguagem após .NET é complemento."""
    assert non_dotnet_core_signal("Full Stack Developer (Python)") == "Python"
    assert non_dotnet_core_signal("Senior Java Developer") == "Java"
    assert non_dotnet_core_signal("Senior JavaScript Developer") == "JavaScript"
    assert non_dotnet_core_signal("TypeScript Engineer") == "TypeScript"
    assert non_dotnet_core_signal("Node.js Engineer") == "Node.js"
    assert non_dotnet_core_signal("Go Backend Engineer") == "Go"
    assert non_dotnet_core_signal("Python Developer (.NET integration)") == "Python"
    assert non_dotnet_core_signal("Senior .NET Engineer") is None
    assert (
        non_dotnet_core_signal("Senior .NET Developer with Python integration")
        is None
    )
    assert (
        non_dotnet_core_signal("Full Stack Developer (ReactJS + .NET C# WebAPI)")
        is None
    )
