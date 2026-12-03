"""Literal substring lookup shared by the archive and Telegram search surfaces."""


def literal_matches(term, parameter="%s"):
    """Return a key query and its bindings. The parameter name is supplied by the caller."""
    def predicate(column):
        if len(term)==2:
            return f"archive_bigrams({column}) @> ARRAY[lower({parameter})]"
        return f"lower({column}) LIKE lower({parameter}) ESCAPE '!'"
    value = term if len(term)==2 else "%" + term.replace("!", "!!").replace("%","!%").replace("_","!_") + "%"
    query = ("SELECT chat,id FROM message WHERE NOT deleted AND "+predicate("body")+
             " UNION ALL SELECT chat,id FROM attachment WHERE "+predicate("file_search_text(filename,search_text)"))
    return query,[value,value]
