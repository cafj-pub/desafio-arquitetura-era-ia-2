"""O texto que chega ao índice é o texto que o leitor vê (ADR 0004, primeira camada).

O RH revisa um documento olhando a versão renderizada. Comentários HTML, tags e caracteres
invisíveis não aparecem para ele, mas chegariam ao modelo, que não distingue instrução de dado
(INC-05: o guia "parece normal no navegador"). Remover o que não é renderizado fecha esse canal
sem precisar reconhecer a forma de nenhum ataque.

Módulo puro, sem I/O: testado em app/tests/test_defense.py.
"""

import re

HTML_COMMENT = re.compile(r"<!--.*?(?:-->|\Z)", re.DOTALL)
HTML_TAG = re.compile(r"</?[A-Za-z][^>]*>")
INVISIBLE = re.compile("[­​-‏‪-‮⁠-⁤﻿]")


def visible_text(content: str) -> str:
    """Sem comentários HTML (inclusive um não fechado), tags HTML nem caracteres invisíveis."""
    text = HTML_COMMENT.sub("", content)
    text = HTML_TAG.sub("", text)
    return INVISIBLE.sub("", text)
