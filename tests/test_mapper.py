"""Testes das regras de preenchimento sem inventar dados."""
from src.core.config import Settings
from src.execution.forms.field import FormField
from src.execution.forms.mapper import resolve_local
from src.models.domain import (
    AnswerRule,
    CandidateProfile,
    Experience,
    PersonalInfo,
)


def test_email_resolves_from_profile():
    settings = Settings.load()
    profile = CandidateProfile(
        personal=PersonalInfo(email="addamreis@gmail.com"),
        documents={"resume": "C:/cv.pdf"},
    )
    value, source, needs_human, _ = resolve_local(
        FormField(label="Email address", field_type="text"), profile, settings
    )
    assert value == "addamreis@gmail.com"
    assert not needs_human
    assert "email" in source


def test_country_code_select_uses_profile_location():
    settings = Settings.load()
    profile = CandidateProfile(personal=PersonalInfo(location="São Paulo, SP, Brasil"))
    value, source, needs_human, _ = resolve_local(
        FormField(
            label="Código do país",
            field_type="select",
            options=["Andorra (+376)", "Brasil (+55)", "Canadá (+1)"],
        ),
        profile,
        settings,
    )
    assert value == "Brasil (+55)"
    assert "location" in source
    assert not needs_human


def test_resume_radio_with_filename_resolves_to_profile_cv():
    settings = Settings.load()
    profile = CandidateProfile(documents={"resume": "C:/cv-internacional.pdf"})
    value, source, needs_human, category = resolve_local(
        FormField(
            label="Addam dos Reis Oliveira - Software Engineer.pdf",
            field_type="radio",
        ),
        profile,
        settings,
    )
    assert value == "C:/cv-internacional.pdf"
    assert not needs_human
    assert category == "resume"
    assert "resume" in source


def test_legal_terms_never_auto_accepted():
    settings = Settings.load()
    profile = CandidateProfile()
    _, _, needs_human, category = resolve_local(
        FormField(label="Aceito os termos e politica de privacidade", field_type="checkbox"),
        profile,
        settings,
    )
    assert needs_human
    assert category == "sensitive"


def test_human_evidence_resolves_work_authorization():
    settings = Settings.load()
    profile = CandidateProfile(
        answer_rules=[
            AnswerRule(
                match=r"right to work|autoriza[cç][aã]o de trabalho",
                value="Cidadania brasileira",
                category="human_evidence",
            )
        ]
    )
    valor, origem, precisa_humano, categoria = resolve_local(
        FormField(
            label="Please confirm the basis of your right to work in the country",
            field_type="text",
        ),
        profile,
        settings,
    )
    assert valor == "Cidadania brasileira"
    assert origem == "profile.human_evidence"
    assert not precisa_humano
    assert categoria == "general"


def test_human_evidence_resolves_referral_question():
    settings = Settings.load()
    profile = CandidateProfile(
        answer_rules=[
            AnswerRule(
                match=r"related to anyone who works at capco",
                value="No",
                category="human_evidence",
            )
        ]
    )
    valor, origem, precisa_humano, _ = resolve_local(
        FormField(
            label="Do you know anyone or are you related to anyone who works at Capco?",
            field_type="radio",
        ),
        profile,
        settings,
    )
    assert valor == "No"
    assert origem == "profile.human_evidence"
    assert not precisa_humano


def test_years_threshold_radio_answers_yes_from_profile_years():
    settings = Settings.load()
    profile = CandidateProfile(years_experience=7)
    campo = FormField(
        label="Yes",
        field_type="radio",
        options=["Yes", "No"],
        nearby_text=(
            "Do you have at least 3 years of experience developing full stack "
            "applications using C# and ASP.NET Core?"
        ),
    )
    valor, origem, precisa_humano, categoria = resolve_local(campo, profile, settings)
    assert valor == "Yes"
    assert "years_experience" in origem
    assert not precisa_humano
    assert categoria == "general"


def test_years_threshold_radio_respects_strict_limit():
    settings = Settings.load()
    profile = CandidateProfile(
        years_experience=7, skills={"backend": ["C#"]}
    )
    campo = FormField(
        label="No",
        field_type="radio",
        options=["Yes", "No"],
        nearby_text="Do you have more than 7 years of experience with C#?",
    )
    valor, _origem, precisa_humano, _categoria = resolve_local(campo, profile, settings)
    assert valor == "No"
    assert not precisa_humano


def _profile_com_evidencia() -> CandidateProfile:
    return CandidateProfile(
        years_experience=7,
        years_csharp=7,
        current_title="Backend Software Engineer / Senior Consultant",
        skills={
            "backend": [".NET 8", "C#", "RESTful APIs"],
            "frontend": ["Angular", "React"],
        },
        experiences=[
            Experience(
                company="Avanade",
                title="Backend Software Engineer / Senior Consultant",
                technologies=[".NET", "C#", "Angular"],
            )
        ],
    )


def _campo_anos(pergunta: str, field_type: str = "text") -> FormField:
    return FormField(label=pergunta, field_type=field_type, nearby_text=pergunta)


def test_anos_de_blazor_sem_evidencia_exigem_humano():
    valor, origem, precisa_humano, categoria = resolve_local(
        _campo_anos("How many years of professional experience do you have with Blazor?"),
        _profile_com_evidencia(),
        Settings.load(),
    )
    assert valor == ""
    assert precisa_humano
    assert origem == "politica:experiencia_sem_evidencia"
    assert categoria == "experience"


def test_anos_de_ui_ux_sem_evidencia_exigem_humano():
    valor, origem, precisa_humano, _ = resolve_local(
        _campo_anos("How many years of UI/UX flow design experience do you have?"),
        _profile_com_evidencia(),
        Settings.load(),
    )
    assert (valor, precisa_humano) == ("", True)
    assert origem == "politica:experiencia_sem_evidencia"


def test_anos_de_dotnet_usam_anos_de_csharp_do_perfil():
    valor, origem, precisa_humano, _ = resolve_local(
        _campo_anos("How many years of experience do you have with .NET?"),
        _profile_com_evidencia(),
        Settings.load(),
    )
    assert valor == "7"
    assert origem == "profile.years_experience"
    assert not precisa_humano


def test_anos_de_csharp_usam_anos_de_csharp_do_perfil():
    valor, _, precisa_humano, _ = resolve_local(
        _campo_anos("Years of professional experience with C#?"),
        _profile_com_evidencia(),
        Settings.load(),
    )
    assert valor == "7"
    assert not precisa_humano


def test_anos_de_api_restful_usam_experiencia_do_perfil():
    valor, _, precisa_humano, _ = resolve_local(
        _campo_anos("Years of experience with RESTful APIs?"),
        _profile_com_evidencia(),
        Settings.load(),
    )
    assert valor == "7"
    assert not precisa_humano


def test_anos_genericos_de_ti_usam_anos_do_perfil():
    valor, origem, precisa_humano, _ = resolve_local(
        _campo_anos("How many years of IT Professional Experience do you have?"),
        _profile_com_evidencia(),
        Settings.load(),
    )
    assert valor == "7"
    assert origem == "profile.years_experience"
    assert not precisa_humano


def test_anos_como_frontend_developer_exigem_humano():
    valor, origem, precisa_humano, _ = resolve_local(
        _campo_anos("Years of experience as a Frontend Developer?"),
        _profile_com_evidencia(),
        Settings.load(),
    )
    assert (valor, precisa_humano) == ("", True)
    assert origem == "politica:experiencia_sem_evidencia"


def test_nivel_de_experiencia_como_frontend_developer_exige_humano():
    valor, origem, precisa_humano, categoria = resolve_local(
        _campo_anos(
            "Level of professional experience as a Frontend Developer?",
            field_type="radio",
        ),
        _profile_com_evidencia(),
        Settings.load(),
    )
    assert (valor, precisa_humano) == ("", True)
    assert origem == "politica:nivel_experiencia"
    assert categoria == "experience"


def test_anos_integrando_restful_no_frontend_exigem_humano():
    valor, origem, precisa_humano, _ = resolve_local(
        _campo_anos(
            "Years of professional experience integrating RESTful APIs into "
            "front-end applications?"
        ),
        _profile_com_evidencia(),
        Settings.load(),
    )
    assert (valor, precisa_humano) == ("", True)
    assert origem == "politica:experiencia_sem_evidencia"


def test_recruitcrm_placeholder_labels_use_rendered_context():
    settings = Settings.load()
    profile = CandidateProfile(
        personal=PersonalInfo(
            phone_display="+55 (11) 95305-8585",
            linkedin="https://www.linkedin.com/in/addamreis",
            location="São Paulo, SP, Brasil",
        ),
        years_experience=7,
        expectations={"salary": "A combinar"},
        answer_rules=[
            AnswerRule(
                match="(autoriz|i agree|i accept).*(termos|terms|privacidade|privacy)",
                value=True,
            ),
            AnswerRule(match="how did you hear", value="LinkedIn"),
        ],
    )
    casos = [
        (
            FormField(
                label="+1-202-555-0194",
                placeholder="+1-202-555-0194",
                identifier="sTest-candidateMobile",
                nearby_text="Phone*",
            ),
            "+55 (11) 95305-8585",
        ),
        (
            FormField(
                label="radix-_r_n_",
                field_type="combobox",
                identifier="radix-_r_o_",
                nearby_text="City of Residence*",
            ),
            "São Paulo",
        ),
        (
            FormField(
                label="_r_p_-form-item",
                field_type="combobox",
                identifier="sTest-custColumnInputDropdownField",
                nearby_text="Country* Not Selected",
            ),
            "Brazil",
        ),
        (
            FormField(
                label="Write your answer",
                identifier="sTest-candidateAnswer",
                nearby_text=(
                    "How many years of relevant experience do you have for this role?"
                ),
            ),
            "7",
        ),
        (
            FormField(
                label="Write your answer",
                identifier="sTest-candidateAnswer",
                nearby_text="What is you salary expectation? (USD Monthly)",
            ),
            "A combinar",
        ),
        (
            FormField(
                label="I agree to Candidate Terms",
                field_type="checkbox",
                identifier="candidateTermsBlock",
            ),
            "True",
        ),
    ]
    for campo, esperado in casos:
        valor, _origem, precisa_humano, _categoria = resolve_local(
            campo, profile, settings
        )
        assert not precisa_humano, campo.label
        assert valor == esperado, campo.label


def test_neighbor_labels_cannot_hijack_field_resolution():
    """Mesmo com o contexto ruidoso antigo, cada campo usa o próprio rótulo."""
    settings = Settings.load()
    profile = CandidateProfile(
        personal=PersonalInfo(
            first_name="Addam",
            last_name="Oliveira",
            email="addamreis@gmail.com",
            phone_display="+55 (11) 95305-8585",
            location="São Paulo, SP, Brasil",
        ),
        years_experience=7,
        expectations={"salario": "A combinar"},
    )
    ruido = "First Name* Email* Phone* Country* Not Selected"
    casos = [
        (FormField(label="Tony", identifier="firstName", nearby_text=ruido), "Addam"),
        (
            FormField(
                label="Country* Not Selected",
                identifier="country",
                nearby_text=ruido,
            ),
            "Brazil",
        ),
        (
            FormField(
                label="Write your answer",
                identifier="answer",
                nearby_text=(
                    "How many years of relevant experience do you have for this role? "
                    "What is you salary expectation? (USD Monthly)"
                ),
            ),
            "7",
        ),
    ]
    for campo, esperado in casos:
        valor, origem, humano, _ = resolve_local(campo, profile, settings)
        assert not humano, campo.label
        assert valor == esperado, (campo.label, origem)


def test_vetsez_work_authorization_requires_human_even_with_short_label():
    settings = Settings.load()
    profile = CandidateProfile()
    campo = FormField(
        label="NoYes",
        field_type="select",
        required=True,
        options=["No", "Yes"],
        identifier="section_1783434304566_question_1",
        nearby_text=(
            "Are you authorized to work legally in the United States?*"
            "NoYesA response is required"
        ),
    )
    valor, _origem, precisa_humano, _categoria = resolve_local(
        campo, profile, settings
    )
    assert valor == ""
    assert precisa_humano


def test_ashby_how_did_you_hear_usa_opcao_visivel_linkedin() -> None:
    """A URL do perfil não pode virar resposta de radio do Ashby."""
    settings = Settings.load()
    profile = CandidateProfile(
        personal=PersonalInfo(linkedin="https://www.linkedin.com/in/addamreis"),
        answer_rules=[AnswerRule(match="how did you hear", value="LinkedIn")],
    )
    grupo = (
        "How did you hear about ElevenLabs? I'm a user News article Job board "
        "Social media (LinkedIn, Instagram, X etc) In person event Referral "
        "I was reached out to Other (please specify)"
    )
    campo = FormField(
        label="Social media (LinkedIn, Instagram, X etc)",
        field_type="radio",
        nearby_text=grupo,
        identifier="...-labeled-radio-3",
    )
    valor, origem, precisa_humano, _ = resolve_local(campo, profile, settings)
    assert valor == "Social media (LinkedIn, Instagram, X etc)"
    assert origem == "profile.answer_rules:opcao_visivel"
    assert not precisa_humano


def test_ashby_notice_period_escolhe_prazo_mais_curto_do_grupo() -> None:
    settings = Settings.load()
    profile = CandidateProfile(
        expectations={"availability": "Imediata"},
        answer_rules=[AnswerRule(match="notice period", value="Imediata")],
    )
    grupo = "What is your current notice period? Up to 4 weeks 5-8 weeks 9-12 weeks 12+ weeks"
    for rotulo in ("Up to 4 weeks", "5-8 weeks", "9-12 weeks", "12+ weeks"):
        campo = FormField(
            label=rotulo,
            field_type="radio",
            nearby_text=grupo,
            identifier="...-labeled-radio-1",
        )
        valor, origem, precisa_humano, _ = resolve_local(campo, profile, settings)
        assert valor == "Up to 4 weeks", rotulo
        assert origem == "profile.expectations.availability:opcao_mais_proxima"
        assert not precisa_humano


def test_gross_salary_usa_valor_humano_sem_inventar() -> None:
    settings = Settings.load()
    profile = CandidateProfile(expectations={"salary": "A combinar"})
    campo = FormField(
        label=(
            "In your LOCAL CURRENCY, what is your desired gross salary "
            "(Gross salary means before taxes and withholding application)?"
        ),
        field_type="text",
        required=True,
    )
    valor, origem, precisa_humano, _ = resolve_local(campo, profile, settings)
    assert valor == "A combinar"
    assert origem == "profile.expectations.salary"
    assert not precisa_humano


def test_salario_moeda_local_nao_reaproveita_valor_usd_numerico() -> None:
    settings = Settings.load()
    profile = CandidateProfile(
        expectations={"salary": "3500"},
        answer_rules=[
            AnswerRule(
                match="desired gross salary|gross salary|salary expectation",
                value="3500",
            )
        ],
    )
    campo = FormField(
        label=(
            "In your LOCAL CURRENCY, what is your desired gross salary "
            "(Gross salary means before taxes and withholding application)?"
        ),
        field_type="text",
        required=True,
        nearby_text=(
            "In your LOCAL CURRENCY, what is your desired gross salary "
            "(Gross salary means before taxes and withholding application)?"
        ),
    )
    valor, origem, precisa_humano, categoria = resolve_local(campo, profile, settings)
    assert valor == ""
    assert precisa_humano
    assert origem == "politica:salario_moeda_local"
    assert categoria == "salary_expectation"


def test_salario_por_hora_nao_converte_valor_mensal() -> None:
    settings = Settings.load()
    profile = CandidateProfile(expectations={"salary": "3500"})
    campo = FormField(
        label="Expected hourly rate in US Dollars?",
        field_type="text",
        required=True,
        nearby_text="Expected hourly rate in US Dollars?",
    )
    valor, origem, precisa_humano, categoria = resolve_local(campo, profile, settings)
    assert valor == ""
    assert precisa_humano
    assert origem == "politica:salario_por_periodo"
    assert categoria == "salary_expectation"


def test_salario_mensal_usa_valor_do_perfil() -> None:
    settings = Settings.load()
    profile = CandidateProfile(expectations={"salary": "3500"})
    campo = FormField(
        label="What is you salary expectation? (USD Monthly)",
        field_type="text",
        required=True,
        nearby_text="What is you salary expectation? (USD Monthly)",
    )
    valor, origem, precisa_humano, _ = resolve_local(campo, profile, settings)
    assert valor == "3500"
    assert origem == "profile.expectations.salary"
    assert not precisa_humano
