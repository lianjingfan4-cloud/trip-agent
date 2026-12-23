"""Build the editable course report. Requires python-docx and Pillow."""
from pathlib import Path
import re

from docx import Document
from docx.shared import Inches, Pt, RGBColor
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.opc.constants import RELATIONSHIP_TYPE as RT


ROOT = Path(__file__).resolve().parent
document = Document()
section = document.sections[0]
section.page_width, section.page_height = Inches(8.5), Inches(11)
section.top_margin = section.bottom_margin = Inches(1)
section.left_margin = section.right_margin = Inches(1)

for name in ['Normal', 'Title', 'Heading 1', 'Heading 2', 'Caption', 'Header', 'Footer']:
    style = document.styles[name]
    style.font.name = 'Times New Roman'
    style.font.color.rgb = RGBColor(0, 0, 0)
    fonts = style.element.get_or_add_rPr().get_or_add_rFonts()
    for attribute in ['asciiTheme', 'hAnsiTheme', 'eastAsiaTheme', 'cstheme']:
        fonts.attrib.pop(qn('w:' + attribute), None)
    fonts.set(qn('w:eastAsia'), 'Arial Unicode MS')
    style.font.size = Pt(12)
    style.paragraph_format.line_spacing = 1.1
    style.paragraph_format.space_after = Pt(6)
    style.paragraph_format.widow_control = True

document.styles['Title'].font.size = Pt(18)
document.styles['Title'].font.bold = True
document.styles['Heading 1'].font.size = Pt(15)
document.styles['Heading 2'].font.size = Pt(13)
for name in ['Heading 1', 'Heading 2']:
    document.styles[name].paragraph_format.space_before = Pt(12)
    document.styles[name].paragraph_format.keep_with_next = True
for border in document.styles['Title'].element.xpath('./w:pPr/w:pBdr/w:bottom'):
    border.set(qn('w:val'), 'nil')
document.styles['Caption'].font.size = Pt(10)
document.styles['Caption'].paragraph_format.keep_with_next = False


def inline(paragraph, text):
    for token in re.split(r'(`[^`]+`|https?://[^\s。]+)', text):
        if token.startswith('http'):
            link = OxmlElement('w:hyperlink')
            link.set(qn('r:id'), paragraph.part.relate_to(token, RT.HYPERLINK, is_external=True))
            run = OxmlElement('w:r')
            props = OxmlElement('w:rPr')
            underline = OxmlElement('w:u')
            underline.set(qn('w:val'), 'single')
            props.append(underline)
            run.append(props)
            value = OxmlElement('w:t')
            value.text = token
            run.append(value)
            link.append(run)
            paragraph._p.append(link)
        else:
            paragraph.add_run(token.strip('`') if token.startswith('`') else token)


def table(lines):
    rows = [[cell.strip() for cell in row.strip().strip('|').split('|')] for row in lines]
    rows = [row for row in rows if not all(re.fullmatch(r'[-: ]+', cell) for cell in row)]
    item = document.add_table(rows=0, cols=len(rows[0]))
    item.autofit = False
    widths = {2: [1.45, 5.05], 3: [1.35, 1.55, 3.6]}.get(len(rows[0]), [6.5 / len(rows[0])] * len(rows[0]))
    # The test table needs more space for the rule description.
    if rows[0][0] == '测试项':
        widths = [1.6, 4.25, .65]
    if rows[0][0] == '需求编号':
        widths = [1.0, 1.65, 3.85]
    for column, width in zip(item.columns, widths):
        column.width = Inches(width)
    for i, row in enumerate(rows):
        cells = item.add_row().cells
        for cell, text, width in zip(cells, row, widths):
            cell.width = Inches(width)
            inline(cell.paragraphs[0], text)
            cell.paragraphs[0].paragraph_format.space_after = Pt(4)
            cell.paragraphs[0].paragraph_format.space_before = Pt(4)
            props = cell._tc.get_or_add_tcPr()
            borders = OxmlElement('w:tcBorders')
            for side in ['top', 'left', 'bottom', 'right']:
                border = OxmlElement('w:' + side)
                for k, v in [('val', 'single'), ('sz', '4'), ('color', 'D9D9D9')]:
                    border.set(qn('w:' + k), v)
                borders.append(border)
            props.append(borders)
            if i == 0:
                shading = OxmlElement('w:shd')
                shading.set(qn('w:fill'), 'ECEFF3')
                props.append(shading)
                for run in cell.paragraphs[0].runs:
                    run.bold = True
                cell.paragraphs[0].paragraph_format.keep_with_next = True
        props = item.rows[-1]._tr.get_or_add_trPr()
        no_split = OxmlElement('w:cantSplit')
        props.append(no_split)
        if i == 0:
            repeat = OxmlElement('w:tblHeader')
            props.append(repeat)
    document.add_paragraph().paragraph_format.space_after = Pt(0)


lines = (ROOT / '项目报告.md').read_text().splitlines()
i = 0
while i < len(lines):
    line = lines[i].strip()
    if not line:
        i += 1
        continue
    if line.startswith('|'):
        rows = []
        while i < len(lines) and lines[i].strip().startswith('|'):
            rows.append(lines[i]); i += 1
        table(rows)
        continue
    image = re.match(r'!\[(.*?)\]\((.*?)\)', line)
    if image:
        p = document.add_paragraph()
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p.paragraph_format.keep_with_next = True
        p.add_run().add_picture(str((ROOT / image[2]).resolve()), width=Inches(6.25))
        caption = document.add_paragraph(image[1], style='Caption')
        caption.alignment = WD_ALIGN_PARAGRAPH.CENTER
    elif line.startswith('# '):
        document.add_paragraph(line[2:], style='Title')
    elif line.startswith('### '):
        document.add_paragraph(line[4:], style='Heading 2')
    elif line.startswith('## '):
        document.add_paragraph(line[3:], style='Heading 1')
    else:
        inline(document.add_paragraph(), line)
    i += 1

footer = section.footer.paragraphs[0]
footer.alignment = WD_ALIGN_PARAGRAPH.CENTER
field = OxmlElement('w:fldSimple')
field.set(qn('w:instr'), 'PAGE')
footer._p.append(field)
document.core_properties.title = 'Trip Agent 智能旅行规划助手项目报告'
document.core_properties.subject = '课程代码实现版本：实现方案与最终效果评估'
document.core_properties.author = 'Trip Agent 项目组'
document.save(ROOT / 'TripAgent项目报告.docx')
print(ROOT / 'TripAgent项目报告.docx')
