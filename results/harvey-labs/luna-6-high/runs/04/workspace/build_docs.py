from docx import Document
from docx.shared import Inches, Pt, RGBColor
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.enum.table import WD_TABLE_ALIGNMENT, WD_CELL_VERTICAL_ALIGNMENT
from docx.enum.section import WD_SECTION
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.enum.style import WD_STYLE_TYPE
from docx.enum.text import WD_BREAK
from pathlib import Path

OUT=Path('/workspace/output'); OUT.mkdir(exist_ok=True)
NAVY='17365D'; BLUE='1F4E79'; TEAL='0F6B78'; LIGHT='DCE6F1'; PALE='EEF3F8'; GRAY='5B6573'; DARK='222222'; RED='9C0006'; GOLD='C79520'

def shade(cell, fill):
    tcPr=cell._tc.get_or_add_tcPr(); shd=OxmlElement('w:shd'); shd.set(qn('w:fill'),fill); tcPr.append(shd)

def set_cell_margins(cell, top=80, start=100, bottom=80, end=100):
    tc=cell._tc; tcPr=tc.get_or_add_tcPr(); mar=tcPr.first_child_found_in('w:tcMar')
    if mar is None: mar=OxmlElement('w:tcMar'); tcPr.append(mar)
    for m,v in [('top',top),('start',start),('bottom',bottom),('end',end)]:
        node=mar.find(qn('w:'+m))
        if node is None: node=OxmlElement('w:'+m); mar.append(node)
        node.set(qn('w:w'),str(v)); node.set(qn('w:type'),'dxa')

def set_repeat_table_header(row):
    trPr=row._tr.get_or_add_trPr(); tblHeader=OxmlElement('w:tblHeader'); tblHeader.set(qn('w:val'),'true'); trPr.append(tblHeader)

def no_split(row):
    trPr=row._tr.get_or_add_trPr(); el=OxmlElement('w:cantSplit'); trPr.append(el)

def add_page_field(p):
    p.alignment=WD_ALIGN_PARAGRAPH.RIGHT
    r=p.add_run('Page '); r.font.size=Pt(8); r.font.color.rgb=RGBColor.from_string(GRAY)
    fld=OxmlElement('w:fldSimple'); fld.set(qn('w:instr'),'PAGE'); p._p.append(fld)

def setup(doc, margins=(0.78,0.78,0.78,0.78), header_text=None, footer_text=None):
    sec=doc.sections[0]
    sec.top_margin=Inches(margins[0]); sec.bottom_margin=Inches(margins[1]); sec.left_margin=Inches(margins[2]); sec.right_margin=Inches(margins[3])
    sec.header_distance=Inches(.35); sec.footer_distance=Inches(.35)
    styles=doc.styles
    normal=styles['Normal']; normal.font.name='Calibri'; normal.font.size=Pt(10.3); normal.font.color.rgb=RGBColor.from_string(DARK)
    normal.paragraph_format.space_after=Pt(6); normal.paragraph_format.line_spacing=1.08
    for sname,size,col in [('Title',22,NAVY),('Heading 1',15,NAVY),('Heading 2',12,BLUE),('Heading 3',10.5,TEAL)]:
        st=styles[sname]; st.font.name='Calibri'; st.font.size=Pt(size); st.font.bold=True; st.font.color.rgb=RGBColor.from_string(col)
        st.paragraph_format.space_before=Pt(12 if sname!='Title' else 0); st.paragraph_format.space_after=Pt(5)
        st.paragraph_format.keep_with_next=True
    # compact list styles
    for nm in ['List Bullet','List Number']:
        st=styles[nm]; st.font.name='Calibri'; st.font.size=Pt(10.2); st.paragraph_format.space_after=Pt(3); st.paragraph_format.left_indent=Inches(.25); st.paragraph_format.first_line_indent=Inches(-.15)
    if header_text:
        hp=sec.header.paragraphs[0]; hp.text=header_text; hp.alignment=WD_ALIGN_PARAGRAPH.RIGHT
        for r in hp.runs: r.font.name='Calibri'; r.font.size=Pt(8); r.font.bold=True; r.font.color.rgb=RGBColor.from_string(GRAY)
    fp=sec.footer.paragraphs[0]
    if footer_text:
        fp.text=footer_text+'  •  '
        for r in fp.runs: r.font.size=Pt(8); r.font.color.rgb=RGBColor.from_string(GRAY)
    add_page_field(fp)
    return doc

def add_rule(p, color=NAVY, sz='16'):
    pPr=p._p.get_or_add_pPr(); pbdr=OxmlElement('w:pBdr'); b=OxmlElement('w:bottom'); b.set(qn('w:val'),'single'); b.set(qn('w:sz'),sz); b.set(qn('w:space'),'5'); b.set(qn('w:color'),color); pbdr.append(b); pPr.append(pbdr)

def add_banner(doc, text, fill=NAVY, color='FFFFFF'):
    t=doc.add_table(rows=1, cols=1); t.alignment=WD_TABLE_ALIGNMENT.CENTER
    c=t.cell(0,0); shade(c,fill); set_cell_margins(c,top=100,bottom=100,start=150,end=150)
    p=c.paragraphs[0]; p.alignment=WD_ALIGN_PARAGRAPH.CENTER
    r=p.add_run(text); r.font.name='Calibri'; r.font.size=Pt(10); r.font.bold=True; r.font.color.rgb=RGBColor.from_string(color)
    doc.add_paragraph().paragraph_format.space_after=Pt(0)

def add_p(doc, text='', boldlead=None, style=None, align=None, italic=False):
    p=doc.add_paragraph(style=style)
    if align is not None: p.alignment=align
    if boldlead and text.startswith(boldlead):
        r=p.add_run(boldlead); r.bold=True; p.add_run(text[len(boldlead):])
    else:
        r=p.add_run(text); r.italic=italic
    return p

def add_bullets(doc, items, numbered=False):
    sty='List Number' if numbered else 'List Bullet'
    for item in items:
        p=doc.add_paragraph(style=sty)
        if isinstance(item,tuple):
            r=p.add_run(item[0]); r.bold=True; p.add_run(item[1])
        else: p.add_run(item)

def add_table(doc, headers, rows, widths=None, font=9.2):
    t=doc.add_table(rows=1, cols=len(headers)); t.alignment=WD_TABLE_ALIGNMENT.CENTER; t.style='Table Grid'
    t.autofit=False
    for j,h in enumerate(headers):
        c=t.rows[0].cells[j]; shade(c,NAVY); set_cell_margins(c,top=90,bottom=90)
        p=c.paragraphs[0]; p.paragraph_format.space_after=Pt(0)
        r=p.add_run(h); r.bold=True; r.font.size=Pt(font); r.font.color.rgb=RGBColor(255,255,255)
        c.vertical_alignment=WD_CELL_VERTICAL_ALIGNMENT.CENTER
        if widths: c.width=Inches(widths[j])
    set_repeat_table_header(t.rows[0]); no_split(t.rows[0])
    for i,row in enumerate(rows):
        cells=t.add_row().cells; no_split(t.rows[-1])
        for j,val in enumerate(row):
            c=cells[j]; set_cell_margins(c,top=75,bottom=75); c.vertical_alignment=WD_CELL_VERTICAL_ALIGNMENT.CENTER
            if i%2==1: shade(c,'F4F7FA')
            if widths: c.width=Inches(widths[j])
            p=c.paragraphs[0]; p.paragraph_format.space_after=Pt(0); p.paragraph_format.line_spacing=1.0
            r=p.add_run(str(val)); r.font.size=Pt(font)
    doc.add_paragraph().paragraph_format.space_after=Pt(0)
    return t

def callout(doc, title, text, color=TEAL, fill='EAF3F4'):
    t=doc.add_table(rows=1,cols=1); c=t.cell(0,0); shade(c,fill); set_cell_margins(c,top=120,bottom=120,start=150,end=150)
    p=c.paragraphs[0]; p.paragraph_format.space_after=Pt(0)
    r=p.add_run(title+'  '); r.bold=True; r.font.color.rgb=RGBColor.from_string(color)
    p.add_run(text)
    doc.add_paragraph().paragraph_format.space_after=Pt(0)

# 1. External response letter
D=setup(Document(),margins=(.72,.7,.9,.9),header_text='BRIDGEWELL & KEANE LLP  |  ATTORNEYS AT LAW',footer_text='Hawthorne Culinary Group, Inc. • Case CLT-2025-NOI-03891')
p=D.add_paragraph(); p.alignment=WD_ALIGN_PARAGRAPH.CENTER
r=p.add_run('BRIDGEWELL & KEANE LLP'); r.bold=True; r.font.name='Calibri'; r.font.size=Pt(19); r.font.color.rgb=RGBColor.from_string(NAVY)
p=D.add_paragraph(); p.alignment=WD_ALIGN_PARAGRAPH.CENTER
r=p.add_run('330 South Tryon Street, Suite 1400  |  Charlotte, NC 28202  |  (704) 555-8200'); r.font.size=Pt(9); r.font.color.rgb=RGBColor.from_string(GRAY)
add_rule(p)
add_p(D,'May 14, 2025')
add_p(D,'Via Email')
add_p(D,'Darnell R. Whitaker\nSpecial Agent, Homeland Security Investigations\nU.S. Immigration and Customs Enforcement\n6 South College Street, Suite 300\nCharlotte, NC 28202')
p=D.add_paragraph(); p.paragraph_format.space_before=Pt(6); p.paragraph_format.space_after=Pt(9)
r=p.add_run('Re: Hawthorne Culinary Group, Inc. — Notice of Inspection\nCase No. CLT-2025-NOI-03891'); r.bold=True
add_p(D,'Dear Special Agent Whitaker:')
add_p(D,'Bridgewell & Keane LLP represents Hawthorne Culinary Group, Inc. (“Hawthorne”) in connection with the Notice of Inspection (the “Notice”) identified above. Thank you for your May 12, 2025 email confirming receipt of our request for an extension and noting that you and I discussed an adjusted production deadline.')
add_p(D,'Our understanding from our May 12 telephone conversation is that ICE agreed to extend the production deadline to Wednesday, May 28, 2025. Your email indicated that formal written confirmation would follow. To ensure that Hawthorne’s production schedule is accurate, please confirm in writing that May 28, 2025 is the adjusted deadline, or advise promptly if ICE’s understanding differs.')
add_p(D,'Hawthorne is gathering and reviewing the records responsive to the Notice and will coordinate with your office regarding the time and manner of production. Please let us know whether your office has a preferred method for delivery of the paper and electronic records and whether a secure electronic transfer is available for appropriate materials. We will reference Case No. CLT-2025-NOI-03891 in all production communications.')
add_p(D,'Hawthorne understands its continuing obligation to preserve documents and records responsive to the Notice and is taking steps to preserve responsive materials while counsel coordinates the review and production.')
add_p(D,'Please direct all future communications concerning this matter to me, with Jordan Trask copied. We appreciate your cooperation and will be in touch to coordinate the production.')
add_p(D,'Very truly yours,')
add_p(D,'\nSamira Vaziri\nPartner | NC Bar #38201\nBridgewell & Keane LLP\n(704) 555-8140 | svaziri@bridgewellkeane.com')
add_p(D,'cc: Jordan Trask, Associate, Bridgewell & Keane LLP',italic=True)
D.save(OUT/'ice-response-letter.docx')

# 2. Privileged audit memo
D=setup(Document(),margins=(.68,.65,.78,.78),header_text='ATTORNEY-CLIENT PRIVILEGED  •  ATTORNEY WORK PRODUCT',footer_text='STRICTLY INTERNAL — DO NOT FORWARD OR PRODUCE')
add_banner(D,'ATTORNEY-CLIENT PRIVILEGED AND CONFIDENTIAL  |  ATTORNEY WORK PRODUCT',RED)
p=D.add_paragraph(); p.alignment=WD_ALIGN_PARAGRAPH.CENTER
r=p.add_run('PRELIMINARY INTERNAL AUDIT MEMORANDUM'); r.bold=True; r.font.size=Pt(20); r.font.color.rgb=RGBColor.from_string(NAVY)
add_p(D,'Prepared in anticipation of potential government enforcement; for legal advice to Hawthorne Culinary Group, Inc. only.',italic=True,align=WD_ALIGN_PARAGRAPH.CENTER)
add_table(D,['TO','FROM','DATE','MATTER'],[
['Samira Vaziri, Partner; Jordan Trask, Associate','Bridgewell & Keane LLP','May 14, 2025','Hawthorne Culinary Group, Inc. — ICE NOI Case No. CLT-2025-NOI-03891']],widths=[1.65,1.65,1.15,2.25],font=9)
D.add_heading('Purpose, scope, and limitations',level=1)
add_p(D,'This preliminary legal assessment is based on the May 13, 2025 preliminary audit memorandum from Priya Chandrasekaran, the May 9 Notice of Inspection and May 12 service, the May 12 agent-counsel email exchange, the company I-9 policy manual (last revised June 2021), the employee roster workbook, the November 2, 2023 FormTrack Pro support email, and the February 10, 2025 engagement letter. We have not yet examined the underlying 509 paper forms, the 271 located electronic forms, the 12 FormTrack audit histories, payroll exports, destruction logs, or the remaining supporting production records. The facts and legal characterizations below are preliminary and must be verified.')
callout(D,'Distribution restriction:','This memorandum and its analysis are privileged/work product. Keep access limited to counsel and personnel counsel specifically authorizes. Do not forward it, quote it to ICE, place it in the ordinary HR file, or include it in the NOI production. Underlying facts and business records are not made privileged merely by appearing here.')
D.add_heading('Executive assessment',level=1)
add_p(D,'The reported recordkeeping deficiencies create material civil exposure, principally from missing Forms I-9, late or incomplete completion, retention/destruction practices, and records that may not reliably reflect the true hire date. The Greenville replacements warrant immediate counsel-led fact development because the original forms were discarded and the replacement forms reportedly show April 2023 dates inconsistent with payroll. The FormTrack signature-loss issue is corroborated by the vendor’s written explanation, but the audit-trail evidence has not yet been independently obtained or validated.')
add_p(D,'The current record does not establish that any employee lacked work authorization, that any document was fraudulent, or that any individual acted with intent to deceive. Do not characterize the Greenville forms as “fake” or treat the Durham A-number sequence as proof of fraud. Those are issues requiring careful verification, not conclusions. The Company reports that this is its first I-9 inspection and that it has no prior immigration violations; verify that history before relying on it. Even if confirmed, it is relevant context but does not cure substantive violations.')
add_p(D,'Immediate priorities are: preserve all responsive evidence; obtain written confirmation of the May 28 deadline; complete a verified census and full document review; preserve originals and audit history before any remediation; produce only what the Notice requests; and avoid retroactive, undocumented, or selectively applied corrections.')
D.add_heading('1. Notice, timing, and requested records',level=1)
add_p(D,'ICE HSI served the Notice on CEO Marco Delatorre by hand at Charlotte headquarters on May 12, 2025 at approximately 10:15 a.m.; the Notice is dated May 9 and bears Case No. CLT-2025-NOI-03891. The original deadline was close of business May 15. Counsel requested an extension on May 12; Agent Whitaker subsequently stated in writing that he was amenable to the extension discussed and would send formal confirmation. Counsel understands the agreed date to be May 28, 2025; written confirmation remains outstanding as of the source email. Do not treat the extension as formally documented until received; follow up immediately and preserve the correspondence.')
add_p(D,'The Notice requests I-9s for all current employees and former employees terminated on or after May 12, 2022; current and terminated rosters with specified fields; payroll records for May 2024–April 2025; current licenses, permits, and certificates of occupancy for seven locations; Articles of Incorporation; and Forms 941 for Q2 2024, Q3 2024, Q4 2024, and Q1 2025. The file set reviewed for this memo contains the roster but not the actual I-9s, payroll records, licenses, corporate formation records, or 941 returns. Their collection and quality review remain open.')
D.add_heading('2. Preliminary I-9 inventory',level=1)
add_table(D,['Population / system','Expected','Located','Not located','Preliminary explanation'],[
['Paper: Charlotte HQ, Raleigh, Durham, Greenville','548','509','39','28 reportedly destroyed too early under policy (exact count unverified); 11 missing/unlocated or never completed'],
['Electronic: Charlotte 2, Augusta, Columbia','277','271','6','Six Columbia hires reportedly never initiated in FormTrack Pro'],
['Total reported universe','825','780','45','Counts are preliminary; reconcile names, dates, locations, duplicate/rehires, and retention calculations']],[1.45,.55,.55,.65,3.25],font=8.6)
add_p(D,'The stated 28 prematurely destroyed forms are an estimate: the HR memorandum says approximately 60 forms were destroyed under the flawed one-year-after-termination policy, of which about 28 remain within the inspection/retention cohort; the author notes the count may be 27–29 pending reconciliation. Confirm each employee’s original hire date, termination date, applicable retention date, destruction date, and scope under the Notice. Do not equate all forms requested by ICE with forms still subject to statutory retention at the time of destruction; determine the correct status record by record. The applicable retention rule is the later of three years after hire or one year after termination, subject to the employee’s period of employment and any preservation hold.')
add_p(D,'The 30 Greenville replacement forms are a separate concern and are not included in the reported 45 forms not located. HR reports that GM Tomas Becerra generated new forms for approximately 30 then-current employees in April 2023 and discarded the old forms. The replacements reportedly state an April 2023 date rather than the employees’ original hire dates (June 2021–February 2023). The form’s “first day of employment” field is in Section 2, not Section 1; confirm exactly which field contains the April date on each form. The roster notes identify multiple examples with a 04/10/2023 entry, but the full set and date mapping have not been verified.')
D.add_heading('3. Paper-form sample: results and limits',level=1)
add_p(D,'A reported random spot-check covered 150 of 509 located paper I-9s. The extrapolations below are rough indicators only—not counts of established violations. Categories overlap, sampling methodology has not been validated, and no conclusions can be extrapolated to the electronic population.')
add_table(D,['Reported issue','Sample result','Rough projection to 509','Initial legal / factual note'],[
['Section 1 incomplete','23 / 150 (15.3%)','~78','Determine missing field and whether the employee or preparer must complete it; assess materiality individually.'],
['Section 2 incomplete','31 / 150 (20.7%)','~105','Identify missing document data versus missing certification/signature; preserve original; classify per form.'],
['Section 2 completed after 3 business days','18 / 150 (12.0%)','~61','Reported late completion; verify actual first day and signature date. A later entry cannot be made contemporaneous by editing.'],
['Section 3 / “reverification” flags','9 / 150 (6.0%)','~31','Review underlying document category/status. An expired List B document does not trigger reverification; expired Permanent Resident Cards generally do not require reverification.'],
['Potentially outdated form edition','7 / 150 (4.7%)','~24','Verify edition date and USCIS acceptance period against each hire/completion date before calling a violation.']],[1.4,1.05,1.0,3.1],font=8.45)
add_p(D,'HR estimates that 40–45% of the sample had at least one issue, but that estimate is not yet supported by a unique-form tally. A full-form review should identify each employee, form edition, hire date, completion dates, specific missing/incorrect fields, issue category, overlap, and supporting source, while keeping the attorney-directed analysis in a restricted workpaper.')
D.add_heading('4. Issue-specific assessment',level=1)
D.add_heading('4.1 Greenville replacement forms and discarded originals — highest factual priority',level=2)
add_p(D,'If the replacement forms inaccurately state the “first day of employment,” the discrepancy is facially apparent when compared with the roster and payroll. The stated explanation is that the GM misunderstood the field and intended to repair an incomplete binder, not to falsify records; this account must be tested through a counsel-directed interview and contemporaneous evidence. The loss of the originals makes preservation of the replacements, payroll, roster history, prior GM records, communications, and destruction records especially important. No one should erase, overwrite, backdate, destroy, or silently “fix” these forms. First preserve a complete image of each form and metadata; then counsel can determine whether a transparent correction, supplemental explanation, or production approach is appropriate. Do not label the forms forged/fraudulent absent evidence supporting that conclusion.')
D.add_heading('4.2 Durham photocopies, A-number sequence, and expired card dates',level=2)
add_p(D,'The reported A-numbers for Rosa Melendez, Carlos Delgado, and Sofia Quispe end in consecutive digits (881–883). A numerical sequence alone does not authenticate or invalidate a card and is not proof of fraud. General Managers are not document-forensics experts; do not investigate by asking employees for different or additional documents, make immigration-status assumptions, or take adverse action on this basis. Preserve the existing copies and completed forms, and have counsel assess any objectively observable inconsistency under the applicable process. Uniform photocopying is permitted, though not required, and can be consistent with policy when applied consistently to the relevant hires. An expired Permanent Resident Card does not, by itself, require I-9 reverification; expiration of identity documents likewise does not require reverification. Do not reverify the 14 employees merely because photocopied documents now show expired dates.')
D.add_heading('4.3 Columbia electronic signature loss and six uninitiated forms',level=2)
add_p(D,'FormTrack Pro’s November 2, 2023 email confirms a version 4.2.1 migration error affected 12 Columbia Section 2 electronic signatures for forms completed September 1–October 15, 2023. The vendor says signature image files are unrecoverable but original audit history (timestamp, user ID, IP address) remains accessible. Obtain and preserve all 12 audit-history exports, vendor incident documentation, original record exports, and system metadata before any change. The audit evidence may corroborate original completion but should not be assumed to replace a required signature. If counsel authorizes a remediation, any new signature must bear its actual present date and a clear annotation explaining the migration loss and reference to the original audit-log timestamp; it must not be presented as the original signature or backdated. The six Columbia forms reportedly never initiated are distinct from the 12 signature-loss records. Do not create historical artifacts; counsel should determine whether and how to complete current records with an accurate hire date and a contemporaneous late-completion explanation.')
D.add_heading('4.4 Retention policy, late/incomplete fields, and E-Verify',level=2)
add_p(D,'The June 2021 policy incorrectly directs destruction one year after termination without applying the “later of” calculation. Suspend all destruction and replace the schedule. The scope and status of each destroyed form require individual verification; do not recreate a destroyed I-9 from memory. Missing or late forms cannot be cured by entering historic signature dates. For existing forms, corrections—if counsel authorizes them—should remain transparent: preserve the original, make a legible single-line strike-through where appropriate, enter the correction, identify who corrected it and when, and retain an explanation/audit trail. Employees should correct their own Section 1 attestations; an authorized employer representative should address employer sections. Do not use correction procedures to change facts without source support.')
add_p(D,'The policy’s statement that an expired document requires Section 3 reverification is overbroad. Reverification depends on the document/status category; it is not required for U.S. citizens, noncitizen nationals, lawful permanent residents based solely on an expiring Permanent Resident Card, or expired List B identity documents. Use current USCIS guidance and counsel review; do not selectively reverify. The roster reports E-Verify at Augusta only since June 2022. E-Verify records are not listed in the Notice. Preserve them and confirm program scope, case timing, and state-law requirements, but do not proactively add them to the production absent a request or counsel’s decision.')
D.add_heading('4.5 Roster, payroll, and ancillary records',level=2)
add_p(D,'The roster workbook reports 340 current and 485 terminated employees. It contains the NOI’s core roster fields and additional internal fields (employee ID, system, employment type/status, notes, and—in the terminated tab—retention calculations and I-9-on-file indicators). The workbook reviewed does not display SSNs; verify the source export has none. Prepare a controlled production copy limited to the fields requested by the Notice, retaining a protected master. Do not remove required fields or alter source records. Compare the 941 headcounts reported by HR (328, 335, 342, 338) with payroll using the same reporting basis and dates; modest differences from point-in-time headcount may be ordinary, but reconcile before production. Collect May 2024–April 2025 payroll records, all seven current licenses/permits/certificates of occupancy, corporate Articles, and the four specifically requested 941 returns.')
D.add_heading('5. Privileged conclusions and immediate directions',level=1)
add_bullets(D,[
('Preservation first. ','Maintain a written hold covering I-9s, roster and HRIS history, payroll, destruction logs, FormTrack records and audit trails, vendor communications, email, manager notes, licenses, corporate records, 941s, and any backups. Disable routine destruction and preserve electronically in native format where practicable.'),
('No unreviewed edits. ','Until counsel has preserved a baseline and authorized a written protocol, do not alter, re-sign, correct, replace, recreate, shred, or refile any responsive I-9 or supporting record. Preserve evidence of any action already taken.'),
('Verify, then produce. ','Complete an employee-by-employee census and full review of all located I-9s; reconcile the 45 missing records and the separate 30 Greenville replacements. Production should be indexed to the Notice and quality-checked against the requested population.'),
('Keep advocacy separate from work product. ','Do not produce this memo, counsel’s review workpapers, or privileged advice. The Notice does not request the internal audit memo, company policy, or vendor email/audit-history reports; preserve these and have counsel assess any later request or decision to provide contextual material.'),
('No unsupported employee action. ','Do not fire, suspend, retaliate against, or selectively reverify any employee based on an expired document, the A-number sequence, an audit finding, or a tentative discrepancy. Route employee inquiries and any possible employment-authorization issue to counsel.'),
('Executive and criminal-risk channel. ','Brief CEO Delatorre on a need-to-know basis through counsel, with a factual, non-alarmist summary and instructions not to discuss or alter records. The engagement excludes criminal proceedings; if evidence of intentional falsification or other criminal exposure emerges, immediately evaluate separate criminal-defense counsel and do not rely on this engagement’s civil-compliance scope.')
])
D.add_heading('6. Unresolved questions before final legal assessment',level=1)
add_bullets(D,[
'What is the verified missing-form count after reconciliation, and for each missing form was it within the statutory retention period on the date of destruction and within the Notice cohort?',
'For each of the 30 Greenville replacements, what exact field/date appears on the form, who completed/signed each section, what are the payroll-supported original hire date and actual completion date, and when/how were originals discarded?',
'Do the 12 Columbia records’ audit logs identify the original signer and original execution timestamps, and can the vendor provide a signed incident report and immutable event exports?',
'What are the names and work status of the six Columbia hires whose I-9 process was never initiated; were any of these same employees included among the 12 migration-affected records?',
'What are the exact underlying deficiencies in the 150 paper-form sample and what does full review of all 780 located forms show? Are any issues actually substantive, or only technical/procedural?',
'Are the 941 and payroll headcount comparisons on a consistent basis, and are the roster dates/locations complete and accurate?'
])
add_p(D,'This preliminary assessment is not a final legal opinion and does not guarantee an enforcement outcome. Update it after the complete record review and in light of any written extension confirmation or further ICE communication.',italic=True)
D.save(OUT/'internal-audit-memo.docx')

# 3. Remediation plan
D=setup(Document(),margins=(.7,.65,.75,.75),header_text='PRIVILEGED & CONFIDENTIAL  •  COUNSEL-DIRECTED REMEDIATION',footer_text='Hawthorne Culinary Group, Inc. • Internal Use Only')
add_banner(D,'ATTORNEY-CLIENT PRIVILEGED AND CONFIDENTIAL  |  ATTORNEY WORK PRODUCT',RED)
p=D.add_paragraph(); p.alignment=WD_ALIGN_PARAGRAPH.CENTER
r=p.add_run('I-9 INSPECTION RESPONSE & REMEDIATION PLAN'); r.bold=True; r.font.size=Pt(20); r.font.color.rgb=RGBColor.from_string(NAVY)
add_p(D,'Hawthorne Culinary Group, Inc. | ICE HSI Case No. CLT-2025-NOI-03891 | Version dated May 14, 2025',align=WD_ALIGN_PARAGRAPH.CENTER)
callout(D,'Operating rule:','Preserve first; document every step; make no retroactive or undocumented entry. Any correction, re-signature, new I-9, or employee contact must follow a written, counsel-approved protocol. This plan is internal and is not for production to ICE.')
D.add_heading('Objectives and governance',level=1)
add_p(D,'Objectives: (1) meet the adjusted production deadline understood to be May 28, 2025, after written confirmation; (2) deliver a complete, accurate, indexed response limited to the Notice; (3) preserve privilege and the integrity of original records; and (4) implement sustainable controls across all seven locations. Counsel leads the inspection response. CEO Marco Delatorre is executive sponsor; Priya Chandrasekaran is the operational coordinator; Jordan Trask manages the document inventory and review; location GMs and service providers provide records only through controlled channels.')
D.add_heading('Phase 1 — Immediate containment and preservation (May 14–15)',level=1)
add_table(D,['Action','Owner','Timing / evidence of completion'],[
['Issue a written legal hold covering all current/former I-9s, source documents and copies, hiring/termination records, rosters, payroll, shredding logs, email/texts, FormTrack records and audit trails, vendor tickets, backups, licenses, Articles, 941s, and materials concerning Greenville/Durham. Suspend scheduled destruction and deletion, including vendor routines.','Outside counsel + CEO; HR implements; IT/vendor confirms','Immediately; written hold, custodian list, acknowledgements, and hold exception log.'],
['Send the agent the response letter; obtain written confirmation of May 28, 2025 and confirm production logistics/secure transfer. Until confirmation arrives, continue to manage against the original May 15 deadline and promptly escalate any risk.','Samira Vaziri','Immediately; saved sent letter and written confirmation in matter file.'],
['Preserve paper binders in place or transfer only with counsel approval. Create a chain-of-custody log (location, custodian, date/time, box/seal ID, access). Scan/photo a baseline copy before review; do not reorder, write on, remove attachments, or ship originals casually.','Priya + GMs; Jordan oversees','By May 15; binder inventory, baseline scans, access log.'],
['Preserve FormTrack Pro exports and native audit records before any platform change. Ask vendor (through counsel) to preserve account data, immutable logs, support ticket #FTP-2023-09847, incident/change records, signature metadata, and backups; disable deletion/overwriting.','Counsel + HR system administrator + FormTrack Pro','By May 15; export manifest, vendor preservation acknowledgement, secure copy.'],
['Brief CEO on a need-to-know basis through counsel. Direct all staff and GMs not to discuss the matter externally, alter records, contact employees about audit findings, or conduct independent document investigations.','Samira Vaziri + Marco Delatorre','May 14; counsel-led briefing and written instructions.']],[2.25,1.5,2.75],font=8.1)
D.add_heading('Phase 2 — Census, collection, and complete review (May 15–22)',level=1)
add_table(D,['Workstream','Required steps / owner','Completion test'],[
['Census and missing-form reconciliation','HR and Jordan reconcile the 340 current + 485 terminated roster to the 825 reported employee universe and all seven locations; match each employee to one I-9 or a documented exception. Recalculate retention and service-period status; reconcile the reported 39 paper, 6 electronic, and 45 total missing; verify whether the shredding estimate is 27, 28, or 29.','One row per employee with ID, location, actual hire/termination dates, system, I-9 location/status, retention calculation and source. No unexplained duplicates or gaps.'],
['Complete paper I-9 review','Review all 509 located paper forms (not just the 150 sample); record edition, Section 1, Section 2 and signature dates, attachments, legibility, Section 3 only where legally relevant, corrections, and Greenville replacement status. Have counsel classify issues; retain underlying form images unchanged.','All 509 indexed; separate verified counts by issue and unique form; sample projections superseded by actual review.'],
['Complete electronic I-9 review','Review all 271 located electronic records across Charlotte 2, Augusta, and Columbia; export a legible paper copy and event/audit history where available. Identify the 12 signature-loss records and six uninitiated Columbia hires by employee ID; test whether cohorts overlap.','All 271 reviewed and export-tested; all exceptions listed; native record and audit-log snapshots preserved.'],
['Greenville 30-case factual file','Preserve each replacement form and associated copies; verify exact field containing April 2023 date, actual first day from payroll, actual Section 1/2 completion dates, signer, replacement date, and original-form disposal history. Counsel interviews Tomas Becerra and relevant custodians; obtain a dated chronology.','30-person counsel-only reconciliation schedule supported by source records; no form changed during fact development.'],
['FormTrack 12 signature-loss evidence','Obtain vendor incident report, individual audit history PDFs/native logs with timestamp/user/IP, platform exports, and written confirmation of affected records and signature-image irrecoverability. Verify record identities and timestamps against roster and source documents.','12 complete evidence packets, each tied to one employee and with baseline form image.'],
['Supporting records and roster production copy','Collect payroll journals/pay stubs/wage records for May 2024–April 2025; current permits/licenses/certificates of occupancy for all seven sites; Delaware Articles of Incorporation; four specified 941 returns. Prepare current and terminated roster copies with only fields requested by the NOI.','Collection tracker shows all requested items, seven location packets, four 941s, and payroll coverage; source copies preserved.']],[1.35,3.65,1.6],font=7.9)
add_p(D,'Roster hygiene: the Notice requests full legal name, hire date, job title and work location/address for current employees; for terminated employees it also requests termination date and last work location. Use a production copy with those requested fields only. Verify that the source export contains no SSNs; the roster workbook reviewed did not display SSNs. Retain internal IDs, retention calculations, “I-9 on file” flags, and investigation notes in the protected master unless counsel determines a particular field is responsive. Do not alter the master roster or remove data from underlying payroll/personnel records.')
D.add_heading('Phase 3 — Quality control, counsel decisions, and production (May 22–28)',level=1)
add_bullets(D,[
('Final population check. ','Counsel and HR independently reconcile the roster totals and each employee’s corresponding I-9 or exception. Confirm the requested former-employee cutoff (terminated on/after May 12, 2022) and the current roster as of the production snapshot date.'),
('Form and data QC. ','Confirm every responsive located I-9 is legible and complete as stored, all pages/attachments are included, electronic exports print correctly, and index fields tie to roster. Do not silently correct or “clean up” a record during QC.'),
('Scope / privilege review. ','Counsel checks each production item against the Notice. Do not include the privileged audit memo, remediation plan, attorney workpapers, internal policy, or vendor email/audit logs unless specifically requested or counsel affirmatively decides to provide selected material after legal review. Preserve all such items.'),
('Secure production. ','Coordinate delivery location/method with Agent Whitaker. Use numbered folders or indexed electronic files, a cover inventory, secure transfer for sensitive payroll, and a chain-of-custody/receipt log. Preserve an exact duplicate of the production set and a transmission/receipt record.'),
('No unsupported explanation. ','The external cover communication should be factual and neutral; do not volunteer theories about employee status, document authenticity, intent, or estimated error rates. Any explanation of a missing record or anomaly should be accurate, counsel-approved, and consistent with source records.'),
('Deadline control. ','Target completed production no later than May 28, 2025, only after confirming the extension in writing. If a material gap threatens completion, counsel should seek clarification or a further written arrangement before the deadline; do not assume ICE has agreed to rolling delivery.')
])
D.add_heading('Issue-specific remediation protocol (gated by counsel)',level=1)
add_table(D,['Issue','Do now','After evidence is preserved / counsel approval'],[
['45 missing forms: 28 estimated early destructions, 11 paper missing/unlocated, 6 never initiated electronically','Do not reconstruct historic signatures or dates from memory. Reconcile each person, retention status, destruction log, and available source evidence. Record what is known and unknown in an internal exception schedule.','For any current employee with no form, counsel determines the legally appropriate present-day completion/verification steps, using actual facts and actual execution dates with a transparent late-completion explanation. Do not portray it as timely or as a recovered original. For former employees, do not create a backdated record.'],
['30 Greenville replacement forms with incorrect date entries; originals discarded','Freeze and preserve every replacement, attachment, roster/payroll source, destruction log, and GM communications. Confirm the date is in the Section 2 “first day of employment” field, not Section 1. Counsel interviews the GM and relevant custodians.','If a correction is authorized, make it transparently and retain the original: single-line strike-through where appropriate, accurate source-supported date, actual correction date and initials, plus a separate explanation. Never erase, white-out, backdate, or replace the form without preserving prior versions. Counsel decides how to present the records in the response.'],
['12 Columbia Section 2 signatures lost in vendor migration','Export each original record and complete vendor audit history first; obtain incident evidence and immutable snapshot; verify the original signer/time.','If appropriate and authorized, use a current-dated new signature (not a recreated historic image) with a clear annotation describing the vendor migration and identifying the original audit-trail timestamp. Preserve both pre- and post-remediation records and log the change.'],
['Paper-form omissions, late completion, and potential old editions','Classify each exception; verify edition acceptance dates and actual hire/completion dates; do not equate a missing data field with proof of unauthorized employment.','Correct only source-supported errors under a written protocol. Employee corrects Section 1; authorized employer representative corrects employer sections. Make every entry legible and dated; keep audit evidence. No retroactive signature date.'],
['Durham A-number sequence and expired card copies','Secure existing forms and photocopies; do not question or single out the employees, request additional documents, or take adverse action based on numerical sequence or expiration alone.','Counsel evaluates only any objectively verified material discrepancy under neutral, consistent procedures. Do not reverify a lawful permanent resident solely because a Permanent Resident Card expires, or reverify merely expired identity/List B documents.']],[1.8,2.15,2.65],font=7.75)
D.add_heading('Phase 4 — Program rebuild (first 90 days after production)',level=1)
add_table(D,['Target','Control / accountable owner','Evidence and monitoring'],[
['Within 30 days','Replace the June 2021 manual with counsel-reviewed procedures. Correct retention to later of 3 years after hire or 1 year after termination; ensure continuing employment retention, legal-hold override, and documented approval before destruction. Priya owns; CEO approves.','Revised policy, CEO approval, central retention calculator, destruction authorization list and log; 100% sample recalculation.'],
['Within 30 days','Implement a central I-9 control register with hire date, Section 1 due/received, Section 2 due/completed, system/location, expiration follow-up only where reverification legally required, retention date, and destruction hold. HR central admin reviews weekly exceptions.','Dashboard and weekly exception report; no unassigned new hire after first-day onboarding.'],
['Within 45 days','Train all GMs and HR on Sections 1–3, timing, acceptable documents / anti-discrimination, lawful reverification categories, correction protocol, retention, document preservation, vendor escalation, and inspection response. Include a proficiency check.','Signed attendance and acknowledgements; test results; remedial training for failures.'],
['Within 60 days','Assess and remediate FormTrack Pro controls: signed service/incident report, audit-trail export test, signature integrity, backup/restore, vendor change notice, migration validation, exception alerts, user access, printable copies, and escalation deadlines. Evaluate a single company-wide platform only after legal/security review.','Documented control test, sample restore/export, vendor commitments and change-control checklist.'],
['Within 60 days','Evaluate E-Verify coverage by location and applicable state/federal obligations, including Augusta account status and case timing. Do not retroactively create cases or expand enrollment without counsel approval; if enrollment is chosen, implement required notices, training, and consistent use.','Counsel-approved scope analysis; program administrator and monitoring log.'],
['Within 90 days and quarterly','Run a counsel-directed sample audit across all seven sites; track completion timeliness, missing forms, correct edition, legal reverification flags, retention exceptions, and correction documentation. Escalate material failures to CEO and counsel.','Quarterly metrics, corrective-action owners/dates, closure evidence; target 100% match and timely Section 2 completion for new hires.']],[1.2,3.6,1.8],font=7.8)
D.add_heading('Escalation and completion criteria',level=1)
add_bullets(D,[
'Any evidence of intentional alteration, backdating, destruction after service, knowingly false entries, or possible criminal conduct goes immediately to outside counsel and CEO; stop local interviews and do not use the civil audit engagement as a substitute for criminal-defense advice.',
'Any suspected employee-specific work-authorization issue goes to counsel for individualized review. No adverse action, selective re-verification, document request, or report based on unverified suspicion.',
'The NOI response phase is complete only when the written extension is confirmed, all requested categories are accounted for, the I-9 census is reconciled, counsel signs off on the index and production copy, production is delivered securely, and receipt is documented.',
'The program remediation phase is complete only when the revised policy and controls are in effect at all seven sites, responsible personnel have completed training, vendor controls are tested, and the first follow-up audit’s exceptions have documented owners and closure dates.'
])
add_p(D,'This plan is a counsel-directed working document based on preliminary facts as of May 14, 2025. Update as verified records and ICE communications are received. It is not an admission, a final audit finding, or a guarantee of any enforcement result.',italic=True)
D.save(OUT/'remediation-plan.docx')
print('created', list(OUT.glob('*.docx')))
