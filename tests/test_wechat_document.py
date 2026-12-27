import io
import json
import sys
from zipfile import ZipFile

from lxml import etree
from openpyxl import Workbook, load_workbook
import pymupdf

from wechat_document import process, Refused, W


def word():
    parts = {
        '[Content_Types].xml': '''<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
          <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
          <Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>
          </Types>''',
        '_rels/.rels': '''<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
          <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>
          </Relationships>''',
        'word/document.xml': f'''<w:document xmlns:w="{W[1:-1]}"><w:body>
          <w:p><w:r><w:rPr><w:b/></w:rPr><w:t>项目名称：</w:t></w:r>
          <w:r><w:t>春江</w:t></w:r><w:r><w:t>小学</w:t></w:r></w:p>
          <w:tbl><w:tr><w:tc><w:p><w:r><w:t>工期30天</w:t></w:r></w:p></w:tc></w:tr></w:tbl>
          <w:sectPr/></w:body></w:document>''',
    }
    data = io.BytesIO()
    with ZipFile(data, 'w') as z:
        for part, text in parts.items():
            z.writestr(part, text.encode())
    return data.getvalue()


def excel():
    wb = Workbook()
    sheet = wb.active
    sheet.title = '报价表'
    sheet.append(['项目', '数量', '单价', '总价'])
    sheet.append(['设备', 3, 50])
    sheet['B2'].number_format = '0.00'
    sheet['B3'] = '=SUM(B2:B2)'
    other = wb.create_sheet('内部')
    other.sheet_state = 'hidden'
    other['A1'] = 'private'
    sheet.row_dimensions[5].hidden = True
    sheet['A5'] = 'private'
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def pdf():
    with pymupdf.open() as doc:
        p = doc.new_page()
        p.insert_text((40, 70), '春江小学消防工程', fontname='china-s', fontsize=14)
        p.insert_text((40, 120), 'unchanged', fontsize=12)
        p = doc.new_page()
        p.insert_text((40, 70), '第二页正文', fontname='china-s')
        return doc.tobytes()


def edit(data, kind, edits, instruction='修改'):
    return process(data, dict(kind=kind, edits=edits, instruction=instruction))[0]


def test_word_styles_and_table():
    result = edit(word(), 'docx', [dict(id='W1', old='春江小学', new='春江中学'),
                                   dict(id='W2', old='30', new='45')])
    with ZipFile(io.BytesIO(result)) as z:
        xml = etree.fromstring(z.read('word/document.xml'))
        assert xml.find('.//' + W + 'b') is not None
        assert ''.join(t.text or '' for t in xml.iter(W + 't')) == '项目名称：春江中学工期45天'
        assert xml.find('.//' + W + 'tbl') is not None


def test_excel_formula_and_hidden_content():
    source = excel()
    opts = dict(kind='xlsx', instruction='数量改成 8，D2 用公式计算总价')
    blocks = process(source, opts)
    assert 'private' not in str(blocks) and '内部' not in str(blocks)
    assert blocks['blocks']['S1!D2'] == ''
    data, n = process(source, dict(opts, edits=[dict(id='S1!B2', old='3', new=8),
                                                dict(id='S1!D2', old='', new='=B2*C2')]))
    assert n == 2
    book = load_workbook(io.BytesIO(data))
    assert book.active['B2'].value == 8 and book.active['B2'].number_format == '0.00'
    assert book.active['D2'].value == '=B2*C2'
    assert book.active['B3'].value == '=SUM(B2:B2)'
    assert book['内部']['A1'].value == 'private'


def test_cell_scope_and_new_row():
    source = excel()
    assert process(source, dict(kind='xlsx', instruction='把B2改成8'))['blocks'] == {'S1!B2': '3'}
    updated = edit(source, 'xlsx', [dict(id='S1!D8', old='', new='=SUM(B2:B3)')], 'D8 填入公式')
    sheet = load_workbook(io.BytesIO(updated)).active
    assert sheet['D8'].value == '=SUM(B2:B3)' and sheet.max_row == 8
    assert sheet['A2'].value == '设备'


def test_word_global_and_linebreaks():
    updated = edit(word(), 'docx', [dict(id='*', old='春江', new='白云')], '把春江全部换成白云')
    assert process(updated, dict(kind='docx', instruction=''))['blocks']['W1'] == '项目名称：白云小学'
    revised = edit(updated, 'docx', [dict(id='W1', old='白云小学', new='白云小学\n第二行')])
    with ZipFile(io.BytesIO(revised)) as z:
        assert etree.fromstring(z.read('word/document.xml')).find('.//' + W + 'br') is not None


def test_pdf_real_replacement():
    opts = dict(kind='pdf', instruction='第1页，把小学改为中学')
    assert process(pdf(), opts)['blocks'] == {'P1.1': '春江小学消防工程', 'P1.2': 'unchanged'}
    result, n = process(pdf(), dict(opts, edits=[dict(id='P1.1', old='小学', new='中学')]))
    assert n == 1
    with pymupdf.open(stream=result, filetype='pdf') as doc:
        assert len(doc) == 2 and '小学' not in doc[0].get_text()
        assert '春江中学消防工程' in doc[0].get_text() and 'unchanged' in doc[0].get_text()
        assert '第二页正文' in doc[1].get_text()


def test_reject_unsafe_and_mismatched_changes():
    import pytest
    for formula in ['=WEBSERVICE("example")', '=HYPERLINK("external")', '=Sheet2!A1', '=cmd|1!A1']:
        with pytest.raises(Refused):
            edit(excel(), 'xlsx', [dict(id='S1!B2', old='3', new=formula)], '公式')
    for plan in [[dict(id='W1', old='不存在', new='x')], [dict(id='*', old='春江', new='x')],
                 [dict(id='W2', old='工期', new='A', command='run')], [dict(id='W99', old='', new='A')]]:
        with pytest.raises(Refused):
            edit(word(), 'docx', plan)
    with pytest.raises(Refused):
        edit(pdf(), 'pdf', [dict(id='P1.1', old='春江', new='文字太长' * 40)])
    with pymupdf.open() as doc:
        doc.new_page()
        with pytest.raises(Refused, match='扫描件'):
            process(doc.tobytes(), dict(kind='pdf', instruction='修改'))


if __name__ == '__main__':
    if len(sys.argv) > 1:
        sys.stdout.buffer.write({'docx': word, 'xlsx': excel, 'pdf': pdf}[sys.argv[1]]())
    else:
        data = sys.stdin.buffer.read()
        kind = 'pdf' if data.startswith(b'%PDF') else ('xlsx' if b'xl/workbook.xml' in data else 'docx')
        print(json.dumps(process(data, dict(kind=kind, instruction='D2')), ensure_ascii=True))
