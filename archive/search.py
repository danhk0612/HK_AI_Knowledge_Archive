"""Literal substring lookup shared by the archive and Telegram search surfaces."""
import re


class SearchSyntax(ValueError):
    pass


def parse_search(text):
    """Space joins terms within each OR branch. A leading minus negates one term."""
    groups = [[]]
    text = text.strip()
    pos = 0
    terms = 0
    while pos < len(text):
        token = re.match(r'(-?)(?:"([^"]+)"|([^\s"]+))(?:\s+|$)', text[pos:])
        if not token:
            raise SearchSyntax('따옴표를 닫고 검색어 사이는 공백으로 구분하세요.')
        minus, phrase, word = token.groups()
        pos += token.end()
        if not minus and word == 'OR':
            if not groups[-1]:
                raise SearchSyntax('OR 양쪽에 검색어를 입력하세요.')
            groups.append([])
            continue
        terms += 1
        if terms > 16:
            raise SearchSyntax('검색 조건은 최대 16개까지 사용할 수 있습니다.')
        groups[-1].append((bool(minus), phrase or word))
    if not groups[-1]:
        raise SearchSyntax('검색어를 입력하세요. OR 양쪽에는 검색어가 필요합니다.')
    return groups


def search_condition(groups, *, ai=False):
    clauses = []
    params = []
    for group in groups:
        predicates = []
        # Use the longest required literal to find candidates through the index.
        # Check the remaining terms on those messages and their own attachments.
        anchor = max((term for excluded,term in group if not excluded), key=len, default=None)
        for excluded, term in group:
            if anchor is None or term == anchor:
                keys, values = literal_matches(term)
                match = "(m.chat,m.id) IN (" + keys + ")"
            else:
                match = """(strpos(lower(coalesce(m.body,'')),lower(%s))>0 OR EXISTS (
                    SELECT 1 FROM attachment f WHERE (f.chat,f.id)=(m.chat,m.id)
                    AND strpos(lower(file_search_text(f.filename,f.search_text)),lower(%s))>0))"""
                values = [term,term]
            if ai:
                match = ("CASE WHEN s.kind IN ('location','contact') THEN "
                         "strpos(lower(s.body),lower(%s))>0 ELSE " + match + " END")
                params.append(term)
            params.extend(values)
            predicates.append(("NOT " if excluded else "") + "(" + match + ")")
        clauses.append("(" + " AND ".join(predicates) + ")")
    return "(" + " OR ".join(clauses) + ")", params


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
