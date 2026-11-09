def parse_line(line):
    fields, field, i, quoted = [], [], 0, False
    started_quote = False
    while i < len(line):
        c = line[i]
        if quoted:
            if c == '"':
                if i + 1 < len(line) and line[i + 1] == '"':
                    field.append('"')
                    i += 1
                else:
                    quoted = False
            else:
                field.append(c)
        elif c == '"' and not field and not started_quote:
            quoted = started_quote = True
        elif c == ",":
            fields.append("".join(field))
            field, started_quote = [], False
        else:
            field.append(c)
        i += 1
    if quoted:
        raise ValueError("unterminated quote")
    fields.append("".join(field))
    return fields
