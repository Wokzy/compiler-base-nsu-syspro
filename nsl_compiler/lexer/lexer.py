from nsl_compiler.lexer import Token, Vocab

STRING_ESCAPES = {"n": "\n", "t": "\t", "\\": "\\", '"': '"'}


class Lexer:
    def __init__(self):
        self.vocab = Vocab(
            [
                Token("INT"),
                Token("EOF"),
                Token("STR"),
                Token("IDENT"),
                Token("RETURN", "return"),
                Token("IF", "if"),
                Token("ELSE", "else"),
                Token("WHILE", "while"),
                Token("BREAK", "break"),
                Token("CONTINUE", "continue"),
                Token("TRUE", "true"),
                Token("FALSE", "false"),
                Token("VAL", "val"),
                Token("VAR", "var"),
                Token("PLUS", "+"),
                Token("MINUS", "-"),
                Token("MULT", "*"),
                Token("DIV", "/"),
                Token("ASSIGN", "="),
                Token("EQ", "=="),
                Token("NE", "!="),
                Token("LT", "<"),
                Token("GT", ">"),
                Token("LE", "<="),
                Token("GE", ">="),
                Token("AND", "&&"),
                Token("OR", "||"),
                Token("NOT", "!"),
                Token("DEF", "def"),
                Token("EXTERN", "extern"),
                Token("COMMA", ","),
                Token("LPAREN", "("),
                Token("RPAREN", ")"),
                Token("LBRACE", "{"),
                Token("RBRACE", "}"),
                Token("INT8", "Int8"),
                Token("INT16", "Int16"),
                Token("INT32", "Int32"),
                Token("INT64", "Int64"),
                Token("BOOL", "Bool"),
                Token("STRING", "String"),
                Token("VOID", "Void"),
                Token("CAST", "cast"),
                Token("COLON", ":"),
                Token("SEMI", ";"),
                Token("ERROR", "<unk>"),
                Token("DOUBLE_QUOTE", '"'),
                Token("LINE_COMMENT", "//"),
                Token("COMMENT_BEGIN", "/*"),
                Token("COMMENT_END", "*/"),
            ]
        )

        self.errors: list[str] = []

    def _error(self, token: Token, message: str) -> None:
        self.errors.append(
            f"Error: line {token.line}, column {token.column}: {message}"
        )

    @staticmethod
    def _scan_string(line: str, opening_quote: Token) -> tuple[Token, int]:
        index = opening_quote.column
        content = []
        invalid_escape = False

        while index < len(line):
            char = line[index]
            index += 1
            if char == '"':
                if invalid_escape:
                    error = Token(
                        "ERROR", "Invalid escape sequence", **opening_quote.location
                    )
                    return error, index

                return Token("STR", "".join(content), **opening_quote.location), index

            if char == "\\":
                if index == len(line):
                    break

                escaped_char = STRING_ESCAPES.get(line[index])
                index += 1

                if escaped_char is None:
                    invalid_escape = (
                        True  # here we continue scanning to reach end of the string
                    )
                    continue

                char = escaped_char

            content.append(char)

        return Token("ERROR", "Unterminated string", **opening_quote.location), index

    def _postprocess(
        self, lines: list[str], raw_tokens: list[list[Token]]
    ) -> list[Token]:
        result = []
        multiline_comment_start = None

        for line, tokens in zip(lines, raw_tokens):
            string_end_column = 0  # Disallow multiline strings

            for token in tokens:
                if token.column <= string_end_column:
                    continue

                if multiline_comment_start is not None:
                    if token.kind == "COMMENT_END":
                        multiline_comment_start = None
                    continue

                if token.kind == "LINE_COMMENT":
                    break

                if token.kind == "COMMENT_BEGIN":
                    multiline_comment_start = token
                    continue

                if token.kind == "DOUBLE_QUOTE":
                    token, string_end_column = self._scan_string(line, token)
                    if token.kind == "ERROR":
                        self._error(token, token.value)

                elif token.kind == "ERROR":
                    self._error(token, "Syntax Error")

                result.append(token)

        if multiline_comment_start is not None:
            error = Token(
                "ERROR",
                value="Unterminated multiline comment",
                **multiline_comment_start.location,
            )
            result.append(error)
            self._error(error, error.value)

        return result

    def tokenize(self, text: str, add_eof: bool = True) -> tuple[list[Token], bool]:
        self.errors = []

        lines = text.split("\n")
        tokens = self._postprocess(lines, self.vocab.raw_tokenize(text))

        if add_eof:
            tokens.append(
                Token(
                    kind="EOF",
                    line=len(lines),
                    column=len(lines[-1]) + 1,
                )
            )

        return tokens, bool(self.errors)
