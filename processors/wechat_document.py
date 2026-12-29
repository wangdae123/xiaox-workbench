"""Bounded in-memory document I/O. No model, command, path or network access in edit plans."""
import io
import json
import math
import posixpath
import re
import sys
import zipfile
from difflib import SequenceMatcher

from wechat_scope import Refused, check, check_cells, check_literal, excel_scope, pdf_pages, review_changes

MAX_FILE = 32 * 1024**2
W = '{http://schemas.openxmlformats.org/wordprocessingml/2006/main}'
X = '{http://schemas.openxmlformats.org/spreadsheetml/2006/main}'
REL = '{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id'
SPACE = '{http://www.w3.org/XML/1998/namespace}space'


class Blocks:
    def __init__(self):
        self.texts = {}
        self.targets = {}
        self.length = 0

    def add(self, key, text, target):
        check(key not in self.texts, '文件内有重复位置，请重新另存后再试。')
        self.length += len(text) + len(key) + 6
        check(len(self.texts) < 3000 and self.length <= 48000 and len(text) <= 12000,
              '可编辑内容较多，请拆分文档后再发。PDF 可指定单页，例如“修改 1 第2页，把甲改成乙”。')
        self.texts[key] = text
        self.targets[key] = target

    def changes(self, plan, instruction):
        check(isinstance(plan, list) and 0 < len(plan) <= 400, '没有可核对的修改，请补充具体要求。')
        changes = {}
        for edit in plan:
            check(isinstance(edit, dict) and set(edit) == {'id', 'old', 'new'})
            key, old, new = (edit[k] for k in ('id', 'old', 'new'))
            if type(old) in (int, float) and math.isfinite(old):
                old = str(old)
            check(isinstance(key, str) and isinstance(old, str))
            if type(new) in (int, float):
                check(math.isfinite(new))
                new = str(new)
            check(isinstance(new, str) and len(new) <= 16000 and not re.search(r'[\x00-\x08\x0b-\x1f]', new))
            if key == '*':
                check(old and len(plan) == 1 and old in instruction)
                keys = [k for k, text in self.texts.items() if old in text]
                check(sum(self.texts[k].count(old) for k in keys) == 1 or
                      re.search(r'所有|全[部文表局]|每[个一处]|统一|都改|都换|all\b', instruction, re.I))
            else:
                check(key in self.texts)
                keys = [key]
            for k in keys:
                text = self.texts[k]
                check(k not in changes and (text == old or (old and text.count(old) == 1) or key == '*'))
                result = new if text == old else text.replace(old, new)
                if result != text:
                    changes[k] = result
        check(changes, '没有匹配到要修改的内容，原件未改动。')
        check(sum(map(len, changes.values())) <= 100000, '修改结果过长，请分次处理。')
        return changes


def xml(data):
    from lxml import etree
    root = etree.fromstring(data, etree.XMLParser(resolve_entities=False, load_dtd=False, no_network=True))
    check(not root.getroottree().docinfo.doctype, '不支持含外部实体的文档。')
    return root


def office_zip(data):
    archive = zipfile.ZipFile(io.BytesIO(data))
    parts = archive.infolist()
    check(len(parts) <= 2500 and sum(i.file_size for i in parts) <= 80 * 1024**2 and
          all(i.file_size <= 24 * 1024**2 for i in parts), '文档解压后过大，请拆分后修改。')
    check(len(set(archive.namelist())) == len(parts) and
          not any(i.flag_bits & 1 or re.search(r'vbaproject\.bin|_xmlsignatures/', i.filename, re.I) for i in parts),
          '不支持加密、签名、宏或异常文档。')
    check('[Content_Types].xml' in archive.namelist(), '请发送标准 DOCX 或 XLSX 文件。')
    return archive


def word_parts(z, blocks):
    names = ['word/document.xml'] + sorted(n for n in z.namelist() if re.fullmatch(r'word/(header|footer)\d+\.xml', n))
    for name in names:
        root = xml(z.read(name))
        for p in root.iter(W + 'p'):
            # Keep table paragraphs separate. Do not combine nested text boxes,
            # hidden/deleted runs, tabs or fields into a replacement string.
            if any(p.find('.//' + W + tag) is not None for tag in ('p', 'fldChar', 'instrText', 'vanish', 'del')):
                continue
            groups = [[]]
            for child in p.iter():
                if child.tag == W + 't':
                    groups[-1].append(child)
                elif child.tag in (W + 'tab', W + 'br', W + 'cr'):
                    groups.append([])
            for group in groups:
                text = ''.join(t.text or '' for t in group)
                if text.strip():
                    blocks.add('W' + str(len(blocks.texts) + 1), text, (name, root, group))


def write_word(nodes, before, after):
    # Retain the run/style of unchanged text, even when a name spans many runs.
    owners = [i for i, node in enumerate(nodes) for _ in (node.text or '')]
    parts = [[] for _ in nodes]
    for op, a, b, c, d in SequenceMatcher(None, before, after).get_opcodes():
        if op == 'equal':
            for i in range(a, b):
                parts[owners[i]].append(before[i])
        elif op != 'delete':
            parts[owners[min(a, len(owners) - 1)]].append(after[c:d])
    from lxml import etree
    for node, part in zip(nodes, parts):
        chunks = re.split(r'([\n\t])', ''.join(part))
        node.text = chunks[0]
        if node.text.strip() != node.text:
            node.set(SPACE, 'preserve')
        for sep, text in zip(chunks[1::2], chunks[2::2]):
            br = etree.Element(W + ('br' if sep == '\n' else 'tab'))
            node.addnext(br)
            node = etree.Element(W + 't')
            node.set(SPACE, 'preserve')
            node.text = text
            br.addnext(node)


def cell_text(cell, shared):
    typ = cell.get('t', 'n')
    if cell.find(X + 'f') is not None:
        return '=' + cell.findtext(X + 'f', '')
    if typ == 'inlineStr':
        return ''.join(t.text or '' for t in cell.iter(X + 't'))
    value = cell.findtext(X + 'v', '')
    return shared[int(value)] if typ == 's' else value


def excel_parts(z, blocks, instruction):
    from openpyxl.utils import coordinate_to_tuple, range_boundaries
    from lxml import etree
    workbook = xml(z.read('xl/workbook.xml'))
    rels = xml(z.read('xl/_rels/workbook.xml.rels'))
    paths = {r.get('Id'): posixpath.normpath(posixpath.join('xl', r.get('Target'))).lstrip('/')
             for r in rels if r.get('TargetMode') != 'External'}
    shared = []
    if 'xl/sharedStrings.xml' in z.namelist():
        shared = [''.join(t.text or '' for t in item.iter(X + 't'))
                  for item in xml(z.read('xl/sharedStrings.xml')).iter(X + 'si')]
    names = [sheet.get('name') for sheet in workbook.iter(X + 'sheet') if sheet.get('state', 'visible') == 'visible']
    chosen, requested, expected, originals, unrestricted = excel_scope(instruction, names)
    check(len(requested) <= 100, '一次指定的单元格过多。')
    direct = requested and not unrestricted
    sheets = {}
    for i, sheet in enumerate(workbook.iter(X + 'sheet'), 1):
        if sheet.get('state', 'visible') != 'visible' or (chosen and sheet.get('name') not in chosen):
            continue
        name = paths.get(sheet.get(REL), '')
        if not name.startswith('xl/worksheets/'):
            continue
        root = xml(z.read(name))
        if root.find(X + 'sheetProtection') is not None:
            continue
        prefix = 'S' + str(i)
        sheets[prefix] = sheet.get('name')
        data = root.find(X + 'sheetData')
        rows = {int(r.get('r')): r for r in data.iter(X + 'row')}
        hidden = [(int(c.get('min')), int(c.get('max'))) for c in root.iter(X + 'col') if c.get('hidden') in ('1', 'true')]
        cells = {c.get('r'): c for c in data.iter(X + 'c')}
        merges = [range_boundaries(m.get('ref')) for m in root.iter(X + 'mergeCell')]
        for coord in (sorted(requested) if direct else [*cells, *sorted(requested - cells.keys())]):
            row, col = coordinate_to_tuple(coord)
            if row > 1048576 or col > 16384 or any(a <= col <= b for a, b in hidden):
                continue
            if row in rows and rows[row].get('hidden') in ('1', 'true'):
                continue
            cell = cells.get(coord)
            if cell is None:
                if any(a <= col <= c and b <= row <= d and (a, b) != (col, row) for a, b, c, d in merges):
                    continue
                # Keep new cells detached until a checked plan actually writes one.
                cell = etree.Element(X + 'c', r=coord)
            formula = cell.find(X + 'f')
            if formula is not None and formula.get('t', 'normal') != 'normal':
                continue
            value = cell_text(cell, shared)
            if coord in originals:
                check(value == originals[coord], '单元格原值和要求不符，请检查表名、位置和原值。')
            if value or coord in requested:
                blocks.add(prefix + '!' + coord, value, (name, root, cell))
    return sheets, workbook, expected, unrestricted


def validate_formulas(blocks, changes):
    from wechat_formula import valid_dependencies
    affected = {}
    for key, new in changes.items():
        if new.startswith('='):
            name, root, cell = blocks.targets[key]
            affected.setdefault(name, (root, set()))[1].add(cell.get('r'))
    for name, (root, changed) in affected.items():
        formulas = {c.get('r'): '=' + c.findtext(X + 'f', '') for c in root.iter(X + 'c')
                    if c.find(X + 'f') is not None}
        for key, value in changes.items():
            part, _, cell = blocks.targets[key]
            if part == name:
                coord = cell.get('r')
                formulas.pop(coord, None)
                if value.startswith('='):
                    formulas[coord] = value
        check(valid_dependencies(formulas, changed), '公式不完整、引用越界、循环引用或含不支持的计算。')


def write_cell(root, cell, value, instruction):
    from lxml import etree
    from openpyxl.utils import coordinate_to_tuple
    if cell.getparent() is None:
        row, col = coordinate_to_tuple(cell.get('r'))
        data = root.find(X + 'sheetData')
        parent = data.find(X + f'row[@r="{row}"]')
        if parent is None:
            parent = etree.Element(X + 'row', r=str(row))
            data.insert(next((j for j, other in enumerate(data) if int(other.get('r')) > row), len(data)), parent)
        parent.insert(next((j for j, other in enumerate(parent) if other.tag != X + 'c' or
                            coordinate_to_tuple(other.get('r'))[1] > col), len(parent)), cell)
    original = cell.get('t', 'n')
    for child in list(cell):
        if child.tag in (X + 'v', X + 'f', X + 'is'):
            cell.remove(child)
    cell.attrib.pop('t', None)
    if value.startswith('='):
        check(re.search(r'公式|计算|求和|合计|汇总|平均|=|[×÷*/]|formula|sum\b', instruction, re.I),
              '未写入未经请求或不受支持的公式。可使用同一工作表内的常用计算公式。')
        etree.SubElement(cell, X + 'f').text = value[1:]
    elif original == 'n' and re.fullmatch(r'-?(?:0|[1-9]\d*)(?:\.\d+)?', value) and len(value) <= 15:
        etree.SubElement(cell, X + 'v').text = value
    else:
        cell.set('t', 'inlineStr')
        text = etree.SubElement(etree.SubElement(cell, X + 'is'), X + 't')
        text.set(SPACE, 'preserve')
        text.text = value


def office(data, kind, instruction, plan, confirmed):
    from lxml import etree
    blocks = Blocks()
    info = {}
    with office_zip(data) as z:
        if kind == 'docx':
            word_parts(z, blocks)
        else:
            info['sheets'], workbook, expected, unrestricted = excel_parts(z, blocks, instruction)
        check(blocks.texts, '没有可编辑的正文或可见单元格，请检查文档是否受保护。')
        if plan is None:
            return dict(info, blocks=blocks.texts)
        changes = blocks.changes(plan, instruction)
        if kind == 'xlsx':
            validate_formulas(blocks, changes)
            exact = check_cells(changes, expected, unrestricted)
        else:
            exact = check_literal(blocks.texts, changes, instruction)
        review = review_changes(blocks, changes, instruction, info.get('sheets'))
        if not exact and not confirmed:
            return {'review': review, 'count': len(changes)}
        modified = {}
        for key, value in changes.items():
            name, root, target = blocks.targets[key]
            if kind == 'docx':
                write_word(target, blocks.texts[key], value)
            else:
                write_cell(root, target, value, instruction)
            modified[name] = root
        if kind == 'xlsx':
            for sheet in modified.values():
                # Readers should determine used range from cells including new ones.
                dim = sheet.find(X + 'dimension')
                if dim is not None:
                    sheet.remove(dim)
                for formula in sheet.iter(X + 'f'):
                    cell = formula.getparent()
                    cached = cell.find(X + 'v')
                    if cached is not None:
                        cell.remove(cached)
            calc = workbook.find(X + 'calcPr')
            if calc is None:
                calc = etree.SubElement(workbook, X + 'calcPr')
            calc.set('fullCalcOnLoad', '1')
            modified['xl/workbook.xml'] = workbook
        output = io.BytesIO()
        with zipfile.ZipFile(output, 'w', zipfile.ZIP_DEFLATED, compresslevel=3) as dest:
            for name in z.namelist():
                content = (etree.tostring(modified[name], encoding='UTF-8', xml_declaration=True, standalone=True)
                           if name in modified else z.read(name))
                dest.writestr(name, content)
        return output.getvalue(), len(changes)


def pdf_document(data, instruction, plan, confirmed):
    import pymupdf as pdf
    pdf.TOOLS.set_small_glyph_heights(True)
    blocks = Blocks()
    with pdf.open(stream=data, filetype='pdf') as doc:
        check(not doc.needs_pass and not doc.is_encrypted and doc.permissions & pdf.PDF_PERM_MODIFY,
              'PDF 已加密或限制修改，请提供可编辑版本。')
        check(doc.get_sigflags() <= 0, 'PDF 含签名字段，请提供未签名的副本。')
        pages = pdf_pages(instruction, len(doc))
        no_text = []
        for n in pages:
            page = doc[n]
            check(not any(True for _ in page.annots(types=[pdf.PDF_ANNOT_REDACT])),
                  'PDF 有尚未应用的涂黑标注，请先在电脑上处理。')
            spans = []
            for block in page.get_text('dict', flags=pdf.TEXTFLAGS_DICT & ~pdf.TEXT_PRESERVE_IMAGES)['blocks']:
                for line in block.get('lines', []):
                    for span in line['spans']:
                        if not span['text'].strip():
                            continue
                        span['horizontal'] = line['dir'] == (1.0, 0.0)
                        spans.append(span)
                        blocks.add(f'P{n+1}.{len(spans)}', span['text'], (n, span, spans))
            if not spans:
                no_text.append(n + 1)
        check(blocks.texts, '这份 PDF 没有可编辑文字，可能是扫描件。请先提供文字版 PDF 或 Word。')
        if plan is None:
            return {'blocks': blocks.texts, 'noTextPages': no_text}
        changes = blocks.changes(plan, instruction)
        check(all(blocks.targets[key][0] in pages for key in changes), '修改超出指定页码。')
        exact = check_literal(blocks.texts, changes, instruction)
        review = review_changes(blocks, changes, instruction)
        if not exact and not confirmed:
            return {'review': review, 'count': len(changes)}
        from wechat_pdf import apply, LayoutError
        try:
            return apply(doc, blocks, changes), len(changes)
        except LayoutError as exc:
            raise Refused(str(exc)) from exc


def process(data, options):
    kind = options['kind']
    check(kind in ('docx', 'xlsx', 'pdf') and 0 < len(data) <= MAX_FILE, '请发送不超过 32 MiB 的 DOCX、XLSX 或文字版 PDF。')
    instruction = options['instruction']
    plan = options.get('edits')
    confirmed = options.get('confirmed') is True
    if kind == 'pdf':
        return pdf_document(data, instruction, plan, confirmed)
    return office(data, kind, instruction, plan, confirmed)


def main():
    # One JSON header followed by raw bytes in both directions. Never log content.
    payload = b''
    try:
        options = json.loads(sys.stdin.buffer.readline(1024 * 1024))
        result = process(sys.stdin.buffer.read(MAX_FILE + 1), options)
        if isinstance(result, tuple):
            payload, count = result
            check(0 < len(payload) <= MAX_FILE, '结果超过正文编辑的 32 MiB 限制，请拆分后再试。')
            header = {'count': count}
        else:
            header = result
    except Refused as exc:
        header, payload = {'error': str(exc)}, b''
    except ImportError:
        header, payload = {'error': '文档组件未安装，请在电脑上重新运行小 X 安装脚本。'}, b''
    except Exception:
        header, payload = {'error': '文档读取或写入失败，请检查文件格式、密码和修改位置。'}, b''
    sys.stdout.buffer.write(json.dumps(header, ensure_ascii=False).encode('utf-8') + b'\n' + payload)


if __name__ == '__main__':
    main()
