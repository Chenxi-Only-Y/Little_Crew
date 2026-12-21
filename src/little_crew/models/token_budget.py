"""Provider-neutral context sizing for model and tool requests."""
import re

def estimate_tokens(text):
    """Approximate mixed CJK, code and Latin text where no vendor tokenizer is available."""
    groups=re.findall(r"[a-zA-Z]+|[0-9]+|\s+|[^\x00-\x7f]+|.",text)
    total=0
    for group in groups:
        if group[0].isascii():
            total+=(len(group)+2)//3 if group[0].isalnum() or group[0].isspace() else len(group)
        else:
            total+=(len(group.encode("utf8"))+1)//2
    return total


def request_tokens(value):
    import json
    return estimate_tokens(json.dumps(value,ensure_ascii=False,separators=(",",":")))
