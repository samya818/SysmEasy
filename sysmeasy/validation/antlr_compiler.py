"""Deterministic SysML v2 syntax validation using the generated ANTLR4 parser."""

from __future__ import annotations

from antlr4 import CommonTokenStream, InputStream
from antlr4.error.ErrorListener import ErrorListener

from sysmeasy.validation.sysml_v2_antlr.SysMLv2Lexer import SysMLv2Lexer
from sysmeasy.validation.sysml_v2_antlr.SysMLv2Parser import SysMLv2Parser


class _SyntaxErrorCollector(ErrorListener):
    def __init__(self) -> None:
        self.errors: list[str] = []

    def syntaxError(self, recognizer, offending_symbol, line, column, message, exception) -> None:
        self.errors.append(f"Line {line}:{column}: {message}")


def check_sysml_syntax(source: str) -> tuple[bool, list[str]]:
    """Parse SysML v2 syntax and return ANTLR diagnostics in the existing contract."""
    if not source.strip():
        return False, ["Line 1: Empty SysML v2 source"]

    errors = _SyntaxErrorCollector()
    lexer = SysMLv2Lexer(InputStream(source))
    lexer.removeErrorListeners()
    lexer.addErrorListener(errors)

    tokens = CommonTokenStream(lexer)
    parser = SysMLv2Parser(tokens)
    parser.removeErrorListeners()
    parser.addErrorListener(errors)
    parser.rootNamespace()

    if not any(token.type == SysMLv2Lexer.PACKAGE for token in tokens.tokens):
        errors.errors.append("Line 1: Missing root 'package' declaration")

    return not errors.errors, errors.errors
