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
    return process(data, dict(kind=kind, edits=edits, instruction=instruction, confirmed=True))[0]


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
    data, n = process(source, dict(opts, confirmed=True, edits=[dict(id='S1!B2', old='3', new=8),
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


def test_pdf_table_uses_embedded_mixed_width_font_and_preserves_unchanged_pixels():
    # This font has half-width digits. A generic CJK replacement would overflow.
    text = '春江小学66号J-4'
    font = pymupdf.Font('china-s')
    with pymupdf.open() as doc:
        page = doc.new_page(width=260, height=160)
        page.insert_font(fontname='F2', fontbuffer=font.buffer)
        page.insert_text((22, 53), text, fontname='F2', fontsize=12)
        right = 22 + font.text_length(text, fontsize=12) + 3
        assert right < 22 + 12 * len(text)
        page.draw_line((right, 32), (right, 65), width=.6)
        page.insert_text((22, 91), '春江中学', fontname='F2', fontsize=12)
        source = doc.tobytes()
        ref = page.get_pixmap(matrix=pymupdf.Matrix(2, 2), clip=(78, 35, 230, 65))
    updated = edit(source, 'pdf', [dict(id='P1.1', old='小学', new='中学')])
    with pymupdf.open(stream=updated, filetype='pdf') as doc:
        page = doc[0]
        line = next(s for b in page.get_text('dict')['blocks'] for l in b['lines']
                    for s in l['spans'] if '66' in s['text'])
        assert line['text'] == '春江中学66号J-4'
        assert line['font'] == font.name and line['size'] == 12
        assert line['origin'] == (22, 53) and line['bbox'][2] < right
        assert ref.samples == page.get_pixmap(matrix=pymupdf.Matrix(2, 2), clip=(78, 35, 230, 65)).samples


def test_pdf_refuses_overflow_in_rectangular_cell_and_unsupported_glyphs():
    import pytest
    with pymupdf.open() as doc:
        page = doc.new_page()
        page.draw_rect((20, 30, 88, 60))
        page.insert_text((23, 50), '1234567890', fontsize=12, fontname='tiro')
        source = doc.tobytes()
    with pytest.raises(Refused, match='超出'):
        edit(source, 'pdf', [dict(id='P1.1', old='1234567890', new='123456789012')])
    with pytest.raises(Refused, match='字体'):
        edit(source, 'pdf', [dict(id='P1.1', old='1234567890', new='中文')])
    updated = edit(source, 'pdf', [dict(id='P1.1', old='1234567890', new='12345678901')])
    with pymupdf.open(stream=updated, filetype='pdf') as doc:
        line = doc[0].get_text('dict')['blocks'][0]['lines'][0]['spans'][0]
        assert line['font'] == 'Times-Roman' and 11 < line['size'] <= 12
        assert line['bbox'][2] < 88


def test_pdf_last_use_of_embedded_font_retains_style():
    with pymupdf.open() as doc:
        page = doc.new_page()
        page.insert_font(fontname='F1', fontbuffer=pymupdf.Font('tibo').buffer)
        page.insert_text((40, 70), 'Budget 2025', fontname='F1', fontsize=12, color=(.2, .3, .4))
        style = page.get_text('dict')['blocks'][0]['lines'][0]['spans'][0]
        source = doc.tobytes()
    updated = edit(source, 'pdf', [dict(id='P1.1', old='2025', new='2026')])
    with pymupdf.open(stream=updated, filetype='pdf') as doc:
        line = doc[0].get_text('dict')['blocks'][0]['lines'][0]['spans'][0]
        assert line['text'] == 'Budget 2026'
        for key in ('font', 'origin', 'size', 'color'):
            assert line[key] == style[key]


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


def test_pdf_scope_limits_model_and_writes_even_with_all():
    import pytest
    with pymupdf.open() as doc:
        for i in range(2):
            page = doc.new_page()
            for y in (70, 120):
                page.insert_text((40, y), '春江小学消防工程', fontname='china-s', fontsize=14)
            page.insert_text((40, 170), f'Page-{i+1}')
        source = doc.tobytes()
        second = doc[1].get_pixmap().samples
    opts = dict(kind='pdf', instruction='只把第1页的春江小学全部改成春江中学')
    meta = process(source, opts)
    assert set(meta['blocks']) == {'P1.1', 'P1.2', 'P1.3'}
    assert 'Page-2' not in str(meta)
    plan = [dict(id='*', old='春江小学', new='春江中学')]
    changed, count = process(source, dict(opts, edits=plan))
    assert count == 2
    with pymupdf.open(stream=changed, filetype='pdf') as doc:
        assert doc[0].get_text().count('春江中学') == 2
        assert doc[1].get_text().count('春江小学') == 2
        assert doc[1].get_pixmap().samples == second
    with pytest.raises(Refused):
        process(source, dict(opts, confirmed=True, edits=[dict(id='P2.1', old='小学', new='中学')]))
    for page in ['第0页', '第3页', '第1页到第2页', '第1、2页', '第1-2页', '最后一页', '第一页']:
        with pytest.raises(Refused, match='页码'):
            process(source, dict(opts, instruction=page + '全部替换'))
    with pymupdf.open() as doc:
        for _ in range(101):
            doc.new_page()
        doc[100].insert_text((40, 70), 'final')
        source = doc.tobytes()
    assert process(source, dict(opts, instruction='第101页全部替换'))['blocks'] == {'P101.1': 'final'}
    with pytest.raises(Refused, match='100 页'):
        process(source, dict(opts, instruction='全文替换'))


def test_exact_and_excluded_fields_are_checked_before_writing():
    import pytest
    opts = dict(kind='docx', instruction='只把春江小学改为春江中学，工期不变')
    good = dict(id='W1', old='小学', new='中学')
    extra = dict(id='W2', old='30', new='99')
    assert process(word(), dict(opts, edits=[good]))[1] == 1
    for edits in [[good, extra], [dict(good, new='中学99')], [extra]]:
        with pytest.raises(Refused):
            process(word(), dict(opts, confirmed=True, edits=edits))
    with pytest.raises(Refused, match='不变'):
        edit(word(), 'docx', [extra], '润色全文，工期不变')
    review = process(word(), dict(kind='docx', instruction='润色正文', edits=[extra]))
    assert review == {'count': 1, 'review': 'W2  "工期30天" → "工期99天"'}


def test_sheet_and_cell_scope_rejects_extra_edits_and_limits_input():
    import pytest
    book = load_workbook(io.BytesIO(excel()))
    book.create_sheet('明细')['B2'] = 50000
    output = io.BytesIO()
    book.save(output)
    source = output.getvalue()
    opts = dict(kind='xlsx', instruction='在报价表!B2把3改为8')
    assert process(source, opts)['blocks'] == {'S1!B2': '3'}
    with pytest.raises(Refused, match='工作表'):
        process(source, dict(opts, instruction='把B2改成8'))
    good = dict(id='S1!B2', old=3, new=8)
    for extra in [dict(id='S3!B2', old=50000, new=0), dict(id='S1!C2', old=50, new=''),
                  dict(id='S1!D2', old='', new=123)]:
        with pytest.raises(Refused):
            process(source, dict(opts, edits=[good, extra], confirmed=True))
    for wrong in [0, 99, '=2*4']:
        with pytest.raises(Refused):
            process(source, dict(opts, edits=[dict(good, new=wrong)]))
    assert process(excel(), dict(opts, instruction='在B2把3改为8'))['blocks'] == {'S1!B2': '3'}
    with pytest.raises(Refused, match='原值'):
        process(excel(), dict(opts, instruction='在B2把4改为8'))


def test_formula_grammar_bounds_dependencies_and_intent():
    import pytest
    source = excel()
    for value in ['=B2*', '=D2+1', '=$D$2', '=SUM(B2:D2)', '=SUM()', '=SUM(B2,)', '=IF(B2)',
                  '=ROUND(B2)', '=B2 C2', '=A1048577', '=XFE1', '=(B2+)', '=+','=(1,2)']:
        with pytest.raises(Refused, match='公式'):
            edit(source, 'xlsx', [dict(id='S1!D2', old='', new=value)], 'D2 写入公式')
    with pytest.raises(Refused, match='公式'):
        edit(source, 'xlsx', [dict(id='S1!B2', old=3, new='=B3+1')], 'B2 写入公式')
    with pytest.raises(Refused, match='公式'):
        edit(source, 'xlsx', [dict(id='S1!B2', old=3, new='=D2'), dict(id='S1!D2', old='', new='=B2')],
             'B2 写入公式，D2 写入公式')
    for instruction in ['在D2写入公式 =B2*C2', 'D2 使用 B2×C2']:
        with pytest.raises(Refused, match='公式'):
            edit(source, 'xlsx', [dict(id='S1!D2', old='', new='=B2+C2')], instruction)
        assert process(source, dict(kind='xlsx', instruction=instruction,
                                    edits=[dict(id='S1!D2', old='', new='=B2*C2')]))[1] == 1
    assert edit(source, 'xlsx', [dict(id='S1!D2', old='', new='=IF(B2>0,ROUND(B2*C2,2),0)')], 'D2 写入公式')


if __name__ == '__main__':
    if len(sys.argv) > 1:
        sys.stdout.buffer.write({'docx': word, 'xlsx': excel, 'pdf': pdf}[sys.argv[1]]())
    else:
        data = sys.stdin.buffer.read()
        kind = 'pdf' if data.startswith(b'%PDF') else ('xlsx' if b'xl/workbook.xml' in data else 'docx')
        print(json.dumps(process(data, dict(kind=kind, instruction='')), ensure_ascii=True))
