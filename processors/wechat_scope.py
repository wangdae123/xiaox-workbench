"""Constraints derived only from the user's instruction, independently of the model."""
import json
import re


class Refused(Exception):
    pass


def check(ok, message='修改内容与原文不符，请指定准确的原文和位置。'):
    if not ok:
        raise Refused(message)


def pdf_pages(instruction, count):
    # Quantity words such as “全部” describe matches within the page.
    scope = re.sub(r'\s+', '', instruction)
    page = re.search(r'第?([0-9]+)页', scope)
    ambiguous = 'PDF 页码范围不明确，请一次指定一个页码，例如“第2页”。'
    if page:
        before, after = scope[:page.start()], scope[page.end():]
        check(not re.search(r'页|全文|全篇|整份|除外|除了|跳过|以外', before + after)
              and not re.search(r'(?:[0-9一二三四五六七八九十][、,，至到~～\-—和及]|前|后|倒数|除|不改|不要改)$', before)
              and not re.match(r'起|以后|之前|之后|以[上下]|[、至到~～\-—和及]第?[0-9]', after), ambiguous)
        n = int(page[1])
        check(1 <= n <= count, 'PDF 页码超出范围。')
        return [n - 1]
    check(not re.search(r'第.{0,10}页|[一二三四五六七八九十百零首末尾上下前后两\d]页|页码|页[:：]?\d', scope), ambiguous)
    check(count <= 100, 'PDF 超过 100 页，请明确指定需要修改的单页。')
    return range(count)


def unquote(value):
    return value.strip().strip('。“”‘’「」"\'')


def literal_request(instruction):
    instruction = re.sub(r'^(?:请|只|在|\s)*第?\s*\d+\s*页\s*[，,]', '', instruction)
    parts = re.split(r'[，,；;。\n]', instruction.strip('。 '))
    if any(not re.fullmatch(r'.+(?:不变|保持原样|不改|不要改)', p.strip()) for p in parts[1:]):
        return None
    phrase = re.sub(r'第?\s*\d+\s*页\s*的?', '', parts[0])
    match = re.fullmatch(r'(?:请|帮我|只|仅|在|\s)*(?:把|将)\s*(.+?)\s*(全部|统一|都|全都)?'
                         r'\s*(?:改成|改为|换成|换为|替换成|替换为)\s*(.+)', phrase)
    if not match:
        return None
    old, new = unquote(match[1]), unquote(match[3])
    return (old, new, bool(match[2])) if old and new else None


def check_literal(texts, changes, instruction):
    request = literal_request(instruction)
    if not request:
        return False
    old, new, all_matches = request
    hits = {k for k, value in texts.items() if old in value}
    if not hits:
        return False
    if any(re.search(re.escape(old) + r'\s*(?:[:：]|\d)', texts[k]) for k in hits) and not old[-1].isdigit():
        # “把工期改成45天” can name a field, not the literal text to replace.
        return False
    mismatch = '修改方案超出指定替换范围或遗漏匹配项，未生成副本。'
    check(changes.keys() <= hits, mismatch)
    if all_matches or sum(texts[k].count(old) for k in hits) == 1:
        # “把工期30天改为45天” can also mean retaining the field label.
        if len(hits) == 1 and re.match(r'\d', new):
            prefix = re.match(r'[^\d]+(?=\d)', old)
            key = next(iter(hits))
            if prefix and changes[key] == texts[key].replace(old, prefix[0] + new):
                return False
        check(changes.keys() == hits and all(changes[k] == texts[k].replace(old, new) for k in hits), mismatch)
        return True
    check(len(changes) == 1, '存在多处匹配，请指定位置或明确要求全部替换。')
    return False


def excel_scope(instruction, names):
    from wechat_formula import ADDRESS, bounds
    # Strip a named sheet before looking for coordinates, e.g. “Sheet1!B2”.
    mentioned = [name for name in names if name and name.casefold() in instruction.casefold()]
    mentioned = [n for n in mentioned if not any(n != other and n in other for other in mentioned)]
    check(len(mentioned) <= 1, '请一次指定一个工作表。')
    text = instruction
    if mentioned:
        text = re.sub(re.escape(mentioned[0]), '', text, flags=re.I)
    elif re.search(r'!|名为.{1,30}的表|工作表[“「"]', text):
        raise Refused('未找到指定工作表，请核对表名。')
    addresses = set()
    expected = {}
    originals = {}
    clauses = re.split(r'[，；;。\n]|,(?![^()]*\))', text)
    unrestricted = False
    for clause in clauses:
        clause = clause.strip().replace('×', '*').replace('÷', '/')
        if not clause:
            continue
        if re.search(r'不变|不要改|不修改|保持原样', clause):
            continue
        found = re.search(fr'(?<![A-Z0-9])({ADDRESS})(?![A-Z0-9])', clause, re.I)
        if not found:
            if re.search(r'改为|改成|换成|写入|填入|修改', clause):
                unrestricted = True
            continue
        coord = found[1].replace('$', '').upper()
        try:
            bounds(coord)
        except ValueError as exc:
            raise Refused('单元格地址超出范围。') from exc
        tail = clause[found.end():].strip()
        check(not re.match(r'[:：、至到]\s*\$?[A-Za-z]+\$?\d', tail), '请分别指定要修改的单元格。')
        addresses.add(coord)
        formula = re.search(r'=(.+)$', tail)
        product = re.search(fr'({ADDRESS}\s*[*+/\-]\s*{ADDRESS})$', tail, re.I)
        if formula:
            expected[coord] = '=' + formula[1].strip()
        elif product:
            expected[coord] = '=' + product[1]
        else:
            value = re.fullmatch(r'(?:单元格)?\s*(?:(?:把|将)(.+?))?\s*(?:改成|改为|填入|写入|设为|换成)\s*(.+)', tail)
            if value and not re.search(r'公式|计算|求和', value[2]):
                expected[coord] = unquote(value[2])
                if value[1]:
                    originals[coord] = unquote(value[1])
    all_sheets = bool(re.search(r'全部工作表|所有工作表|每个工作表', text))
    if addresses and not mentioned and len(names) > 1 and not all_sheets:
        raise Refused('有多个可见工作表，请指定表名和单元格，例如“报价表!B2 改为 8”。')
    return mentioned, addresses, expected, originals, unrestricted or all_sheets


def check_cells(changes, expected, unrestricted):
    explicit = set()
    for key, value in changes.items():
        coord = key.split('!')[1]
        if coord not in expected:
            continue
        target = expected[coord]
        if target.startswith('='):
            equal = re.sub(r'\s+', '', target).upper() == re.sub(r'\s+', '', value).upper()
        else:
            equal = target == value
        check(equal, '修改方案与指定单元格的内容或公式不一致。')
        explicit.add(coord)
    check(set(expected) <= explicit, '修改方案遗漏指定的单元格。')
    return not unrestricted and len(changes) == len(explicit)


def review_changes(blocks, changes, instruction, sheets=None):
    # Never silently accept changes to a field explicitly excluded by the user.
    excluded = re.findall(r'(?:不要修改|不要改|不修改|别改|保留)\s*([^，,。；;\s]+)|'
                          r'([^，,。；;\s]+?)(?:保持不变|不变|不修改|不改)', instruction)
    lines = []
    for key, new in changes.items():
        old = blocks.texts[key]
        label = key
        if sheets:
            prefix, coord = key.split('!')
            label = sheets[prefix] + '!' + coord
        for a, b in excluded:
            term = unquote(a or b)
            if not term or term in ('其他', '其它', '其余'):
                continue
            field = re.escape(term) + r'[^，,。；;\n]*'
            if term.upper() == label.split('!')[-1].upper() or re.findall(field, old) != re.findall(field, new):
                raise Refused('修改涉及要求保持不变的内容，请重新指定范围。')
        lines.append(f'{label}  {json.dumps(old, ensure_ascii=False)} → {json.dumps(new, ensure_ascii=False)}')
    return '\n'.join(lines)
