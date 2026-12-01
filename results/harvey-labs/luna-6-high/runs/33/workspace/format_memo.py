from docx import Document
from docx.shared import Inches, Pt, RGBColor
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.enum.table import WD_TABLE_ALIGNMENT, WD_CELL_VERTICAL_ALIGNMENT
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.enum.section import WD_SECTION

p='/workspace/output/governance-diligence-memo.docx'
d=Document(p)

# Page setup
for sec in d.sections:
    sec.top_margin=Inches(.72); sec.bottom_margin=Inches(.72)
    sec.left_margin=Inches(.8); sec.right_margin=Inches(.8)
    sec.header_distance=Inches(.3); sec.footer_distance=Inches(.3)
    sec.page_width=Inches(8.5); sec.page_height=Inches(11)

# Defaults
normal=d.styles['Normal']
normal.font.name='Aptos'
normal.font.size=Pt(10)
normal.font.color.rgb=RGBColor(35,42,50)
normal.paragraph_format.space_after=Pt(5.5)
normal.paragraph_format.line_spacing=1.1
for name,size,color in [('Title',23,'17365D'),('Heading 1',15,'17365D'),('Heading 2',12.5,'1F4E79'),('Heading 3',10.5,'2F5597')]:
    s=d.styles[name]
    s.font.name='Aptos Display' if name in ('Title','Heading 1') else 'Aptos'
    s.font.size=Pt(size); s.font.bold=True; s.font.color.rgb=RGBColor.from_string(color)
    s.paragraph_format.space_before=Pt(11 if name!='Title' else 0)
    s.paragraph_format.space_after=Pt(5)
    s.paragraph_format.keep_with_next=True
# Title/header
if d.paragraphs:
    d.paragraphs[0].style='Title'
    d.paragraphs[0].paragraph_format.space_after=Pt(12)

# Style paragraphs, lists, tables
for para in d.paragraphs:
    if para.style.name.startswith('Heading'):
        para.paragraph_format.keep_with_next=True
    if para.style.name in ('List Bullet','List Number'):
        para.paragraph_format.left_indent=Inches(.25)
        para.paragraph_format.first_line_indent=Inches(-.15)
        para.paragraph_format.space_after=Pt(3)

for t in d.tables:
    t.alignment=WD_TABLE_ALIGNMENT.CENTER
    t.autofit=True
    # Table borders and cell content
    for ri,row in enumerate(t.rows):
        trPr=row._tr.get_or_add_trPr()
        cant=OxmlElement('w:cantSplit'); trPr.append(cant)
        for cell in row.cells:
            cell.vertical_alignment=WD_CELL_VERTICAL_ALIGNMENT.TOP
            tcPr=cell._tc.get_or_add_tcPr()
            mar=OxmlElement('w:tcMar')
            for side,val in [('top','65'),('start','75'),('bottom','65'),('end','75')]:
                el=OxmlElement('w:'+side); el.set(qn('w:w'),val); el.set(qn('w:type'),'dxa'); mar.append(el)
            tcPr.append(mar)
            for para in cell.paragraphs:
                para.paragraph_format.space_after=Pt(1.5)
                para.paragraph_format.line_spacing=1.0
                for run in para.runs:
                    run.font.name='Aptos'; run.font.size=Pt(7.7)
            if ri==0:
                shd=OxmlElement('w:shd'); shd.set(qn('w:fill'),'17365D'); tcPr.append(shd)
                for para in cell.paragraphs:
                    for run in para.runs:
                        run.font.bold=True; run.font.color.rgb=RGBColor(255,255,255)
    # header row repeat
    if t.rows:
        trPr=t.rows[0]._tr.get_or_add_trPr()
        tblHeader=OxmlElement('w:tblHeader'); tblHeader.set(qn('w:val'),'true'); trPr.append(tblHeader)
    # subtle borders
    tblPr=t._tbl.tblPr
    borders=OxmlElement('w:tblBorders')
    for edge in ('top','left','bottom','right','insideH','insideV'):
        tag=OxmlElement('w:'+edge); tag.set(qn('w:val'),'single'); tag.set(qn('w:sz'),'4'); tag.set(qn('w:color'),'B7C9D6'); borders.append(tag)
    tblPr.append(borders)

# Header/footer
for sec in d.sections:
    header=sec.header
    hp=header.paragraphs[0]
    hp.alignment=WD_ALIGN_PARAGRAPH.RIGHT
    hp.text='ATTORNEY–CLIENT PRIVILEGED  |  ATTORNEY WORK PRODUCT'
    for r in hp.runs:
        r.font.name='Aptos'; r.font.size=Pt(7.5); r.font.bold=True; r.font.color.rgb=RGBColor(120,35,35)
    # bottom border
    pPr=hp._p.get_or_add_pPr(); pBdr=OxmlElement('w:pBdr'); bottom=OxmlElement('w:bottom'); bottom.set(qn('w:val'),'single'); bottom.set(qn('w:sz'),'4'); bottom.set(qn('w:space'),'4'); bottom.set(qn('w:color'),'B7C9D6'); pBdr.append(bottom); pPr.append(pBdr)
    fp=sec.footer.paragraphs[0]
    fp.text=''
    fp.alignment=WD_ALIGN_PARAGRAPH.CENTER
    run=fp.add_run('TERRAVOX GOVERNANCE DILIGENCE  •  CONFIDENTIAL  •  ')
    run.font.name='Aptos'; run.font.size=Pt(7.5); run.font.color.rgb=RGBColor(100,100,100)
    fld=OxmlElement('w:fldSimple'); fld.set(qn('w:instr'),'PAGE'); fp._p.append(fld)

d.core_properties.title='Terravox Governance Diligence Memorandum'
d.core_properties.subject='Proposed Hargrove acquisition of Terravox Systems, Inc.'
d.core_properties.author='Whitfield & Crane LLP — Governance Diligence Team'
d.core_properties.keywords='Privileged, attorney work product, governance diligence, Terravox'
d.save(p)
