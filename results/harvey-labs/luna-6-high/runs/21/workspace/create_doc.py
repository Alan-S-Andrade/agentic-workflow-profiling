from docx import Document
from docx.shared import Inches, Pt, RGBColor
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.enum.table import WD_TABLE_ALIGNMENT, WD_CELL_VERTICAL_ALIGNMENT
from docx.enum.section import WD_SECTION
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.enum.style import WD_STYLE_TYPE

OUT='/workspace/output/compromise-baa-terms.docx'

doc=Document()
sec=doc.sections[0]
sec.top_margin=Inches(.68); sec.bottom_margin=Inches(.68); sec.left_margin=Inches(.72); sec.right_margin=Inches(.72)
sec.header_distance=Inches(.32); sec.footer_distance=Inches(.32)

# palette
NAVY='17365D'; BLUE='1F4E79'; TEAL='0F6B78'; LTBLUE='DCE6F1'; PALE='EAF2F8'; GRAY='666666'; LIGHT='F2F2F2'; GOLD='C69214'; WHITE='FFFFFF'; RED='9C0006'

styles=doc.styles
normal=styles['Normal']; normal.font.name='Aptos'; normal.font.size=Pt(9.5); normal.font.color.rgb=RGBColor(35,35,35)
normal.paragraph_format.space_after=Pt(4); normal.paragraph_format.line_spacing=1.06
for nm,size,col in [('Title',27,NAVY),('Subtitle',13,TEAL),('Heading 1',18,NAVY),('Heading 2',13,BLUE),('Heading 3',10.5,TEAL)]:
    st=styles[nm]; st.font.name='Aptos Display' if nm in ('Title','Heading 1','Heading 2') else 'Aptos'; st.font.size=Pt(size); st.font.bold=nm not in ('Subtitle',); st.font.color.rgb=RGBColor.from_string(col)
    st.paragraph_format.space_before=Pt(10 if nm!='Title' else 0); st.paragraph_format.space_after=Pt(5)
# small styles
if 'Clause Text' not in styles:
    st=styles.add_style('Clause Text',WD_STYLE_TYPE.PARAGRAPH)
else: st=styles['Clause Text']
st.font.name='Aptos'; st.font.size=Pt(9); st.paragraph_format.space_after=Pt(4); st.paragraph_format.line_spacing=1.02
if 'Small Note' not in styles: st=styles.add_style('Small Note',WD_STYLE_TYPE.PARAGRAPH)
else: st=styles['Small Note']
st.font.name='Aptos'; st.font.size=Pt(8); st.font.italic=True; st.font.color.rgb=RGBColor.from_string(GRAY); st.paragraph_format.space_after=Pt(3)

# header/footer
header=sec.header.paragraphs[0]
header.alignment=WD_ALIGN_PARAGRAPH.RIGHT
r=header.add_run('PRIVILEGED & CONFIDENTIAL  |  ATTORNEY WORK PRODUCT'); r.bold=True; r.font.name='Aptos'; r.font.size=Pt(7.5); r.font.color.rgb=RGBColor.from_string(GRAY)
footer=sec.footer.paragraphs[0]
footer.alignment=WD_ALIGN_PARAGRAPH.CENTER
r=footer.add_run('Meridian Health Partners  •  BAA-2025-MHP-QDS-0714  •  '); r.font.size=Pt(7.5); r.font.color.rgb=RGBColor.from_string(GRAY)
fld=OxmlElement('w:fldSimple'); fld.set(qn('w:instr'),'PAGE'); footer._p.append(fld)


def shade(cell, fill):
    tcPr=cell._tc.get_or_add_tcPr(); shd=tcPr.find(qn('w:shd'))
    if shd is None: shd=OxmlElement('w:shd'); tcPr.append(shd)
    shd.set(qn('w:fill'),fill)

def set_cell_margins(cell, top=80, start=90, bottom=80, end=90):
    tc=cell._tc; tcPr=tc.get_or_add_tcPr(); mar=tcPr.first_child_found_in('w:tcMar')
    if mar is None: mar=OxmlElement('w:tcMar'); tcPr.append(mar)
    for m,v in [('top',top),('start',start),('bottom',bottom),('end',end)]:
        el=mar.find(qn('w:'+m))
        if el is None: el=OxmlElement('w:'+m); mar.append(el)
        el.set(qn('w:w'),str(v)); el.set(qn('w:type'),'dxa')

def set_repeat_table_header(row):
    trPr=row._tr.get_or_add_trPr(); tblHeader=OxmlElement('w:tblHeader'); tblHeader.set(qn('w:val'),'true'); trPr.append(tblHeader)

def set_widths(table,widths):
    table.autofit=False
    for row in table.rows:
        for i,w in enumerate(widths):
            row.cells[i].width=Inches(w)

def format_table(table, widths=None, header=True, font=8.2):
    table.alignment=WD_TABLE_ALIGNMENT.CENTER
    if widths: set_widths(table,widths)
    table.style='Table Grid'
    for ri,row in enumerate(table.rows):
        if ri==0 and header:
            set_repeat_table_header(row)
        for cell in row.cells:
            cell.vertical_alignment=WD_CELL_VERTICAL_ALIGNMENT.TOP; set_cell_margins(cell)
            if ri==0 and header: shade(cell,NAVY)
            for p in cell.paragraphs:
                p.paragraph_format.space_after=Pt(2); p.paragraph_format.line_spacing=1.0
                for run in p.runs:
                    run.font.name='Aptos'; run.font.size=Pt(font)
                    if ri==0 and header: run.font.bold=True; run.font.color.rgb=RGBColor(255,255,255)
    return table

def add_table(headers, rows, widths=None, font=8.2):
    t=doc.add_table(rows=1,cols=len(headers))
    for i,h in enumerate(headers): t.rows[0].cells[i].text=h
    for row in rows:
        cells=t.add_row().cells
        for i,val in enumerate(row):
            cells[i].text=''
            # multiline with bullet-like separation
            if isinstance(val,list):
                for j,x in enumerate(val):
                    p=cells[i].paragraphs[0] if j==0 else cells[i].add_paragraph()
                    p.paragraph_format.space_after=Pt(2)
                    p.add_run(x)
            else: cells[i].paragraphs[0].add_run(str(val))
    format_table(t,widths,True,font)
    return t

def para(text='', style=None, bold_lead=None, align=None):
    p=doc.add_paragraph(style=style)
    if align is not None: p.alignment=align
    if bold_lead and text.startswith(bold_lead):
        p.add_run(bold_lead).bold=True; p.add_run(text[len(bold_lead):])
    else: p.add_run(text)
    return p

def rich_para(parts, style=None):
    p=doc.add_paragraph(style=style)
    for text,bold,italic in parts:
        r=p.add_run(text); r.bold=bold; r.italic=italic
    return p

def bullet(text, level=0, style=None):
    p=doc.add_paragraph(style=style or 'Normal')
    p.style='List Bullet' if level==0 else 'List Bullet 2'
    p.paragraph_format.left_indent=Inches(.22 + .18*level); p.paragraph_format.first_line_indent=Inches(-.14)
    p.paragraph_format.space_after=Pt(2)
    p.add_run(text)
    return p

def numbered(text):
    p=doc.add_paragraph(style='List Number'); p.paragraph_format.space_after=Pt(2); p.add_run(text); return p

def h(text, level=1): doc.add_heading(text,level=level)

def label(text):
    p=doc.add_paragraph(); p.paragraph_format.space_before=Pt(6); p.paragraph_format.space_after=Pt(3)
    r=p.add_run(text.upper()); r.bold=True; r.font.size=Pt(8.5); r.font.color.rgb=RGBColor.from_string(TEAL)
    return p

def clause(text):
    # paragraphs split by explicit newline
    for block in text.strip().split('\n\n'):
        p=doc.add_paragraph(style='Clause Text')
        p.paragraph_format.left_indent=Inches(.12); p.paragraph_format.right_indent=Inches(.08)
        p.add_run(block)

def ladder(title, meridian, quantis):
    h(title,2)
    t=add_table(['Party','Fallback ladder (Opening → Midpoint → Fallback → Walk-away)'],[
        ('Meridian',meridian),('Quantis',quantis)],widths=[1.05,6.0],font=8.1)
    # shade first column rows
    for row in t.rows[1:]:
        shade(row.cells[0],PALE)
        for r in row.cells[0].paragraphs[0].runs:r.bold=True

def rationale(title, body):
    h(title,2)
    for item in body:
        if isinstance(item,tuple) and item[0]=='bullet': bullet(item[1])
        elif isinstance(item,tuple) and item[0]=='p': para(item[1], style='Small Note' if item[1].startswith('Cross-reference note:') else None)
        elif isinstance(item,tuple) and item[0]=='talk':
            p=doc.add_paragraph(); p.paragraph_format.left_indent=Inches(.15); p.paragraph_format.space_after=Pt(3)
            r=p.add_run('Talking point: '); r.bold=True; r.font.color.rgb=RGBColor.from_string(TEAL); p.add_run(item[1])

# COVER
p=doc.add_paragraph(); p.paragraph_format.space_before=Pt(48); p.alignment=WD_ALIGN_PARAGRAPH.CENTER
r=p.add_run('PROPOSED COMPROMISE\nBAA TERMS'); r.bold=True; r.font.name='Aptos Display'; r.font.size=Pt(29); r.font.color.rgb=RGBColor.from_string(NAVY)
p=doc.add_paragraph(); p.alignment=WD_ALIGN_PARAGRAPH.CENTER; p.paragraph_format.space_before=Pt(10)
r=p.add_run('Clause Language • Fallback Ladders • Negotiation Rationale'); r.font.size=Pt(14); r.font.color.rgb=RGBColor.from_string(TEAL)
p=doc.add_paragraph(); p.alignment=WD_ALIGN_PARAGRAPH.CENTER; p.paragraph_format.space_before=Pt(26)
r=p.add_run('BAA-2025-MHP-QDS-0714'); r.bold=True; r.font.size=Pt(13)
p=doc.add_paragraph(); p.alignment=WD_ALIGN_PARAGRAPH.CENTER
r=p.add_run('Meridian Health Partners, LLC  |  Covered Entity\nQuantis Data Solutions, Inc.  |  Business Associate'); r.font.size=Pt(11)
p=doc.add_paragraph(); p.alignment=WD_ALIGN_PARAGRAPH.CENTER; p.paragraph_format.space_before=Pt(20)
r=p.add_run('Prepared for internal decision-making and the resumed negotiation session\nMay 2025  •  Proposed insertion language for BAA §§ 4.1, 5, 6.1, 8 and 9'); r.font.size=Pt(10); r.font.color.rgb=RGBColor.from_string(GRAY)
# callout
p=doc.add_paragraph(); p.paragraph_format.space_before=Pt(35); p.alignment=WD_ALIGN_PARAGRAPH.CENTER
r=p.add_run('PRIVILEGED & CONFIDENTIAL  |  ATTORNEY-CLIENT COMMUNICATION  |  ATTORNEY WORK PRODUCT'); r.bold=True; r.font.size=Pt(8.5); r.font.color.rgb=RGBColor.from_string(RED)
p=doc.add_paragraph(); p.alignment=WD_ALIGN_PARAGRAPH.CENTER; p.paragraph_format.left_indent=Inches(.55); p.paragraph_format.right_indent=Inches(.55)
r=p.add_run('The clause text is drafted for potential insertion. The negotiation ladders, rationale, and authority notes are internal work product and are not for circulation to Quantis or its counsel. Confirm final cross-references, defined terms, applicable law, and executive approvals before execution.'); r.font.size=Pt(9); r.italic=True

doc.add_page_break()

h('Executive Recommendation',1)
para('Use the proposed clauses below as a coordinated package, not as five independent concessions. The package protects Meridian’s OCR Corrective Action Plan (CAP) posture while giving Quantis operating room: early but tiered incident notice, defined and capped breach-related liability, a workable subcontractor notice-and-escalation process, controlled expert de-identification with a limited data utility right, and a 90-day transition with tightly bounded residual retention.')
add_table(['Decision item','Recommended landing','Approval / implementation note'],[
('Breach notice','24-hour preliminary alert; formal written notice no later than 10 calendar days from Discovery.','At Meridian’s hard outside limit. Below Quantis’s current 30-day authorized midpoint/fallback; obtain Priya Ramachandran approval. Flow down accelerated notice to Nimbus and Crestline.'),
('Indemnity','3× ACV General Cap ($25.92M); $43.2M TCV Super Cap for gross negligence/willful misconduct and BA-attributable OCR fines.','At Meridian fallback and Quantis stated upper walk-away, but above Quantis’s 2× ACV authorized fallback. Executive approval required. Confirm insurance against MSA § 13.1(c).'),
('Subcontractors','30-day advance notice; objection within 15 business days; deemed consent absent timely objection; executive escalation; annual audit through BA and breach-triggered audit.','No unilateral veto without escalation; preserve meaningful CE notice, review, and evidence rights. Amend existing sub-BAAs.'),
('De-identification','Expert Determination only; mutually approved roster of ≥3 experts; 24-month recertification plus event triggers; internal improvement and gated aggregated benchmarks only.','Addresses both OCR letters and SOC 2 Privacy observation. No external research use or transfer/licensing of source data.'),
('Termination / PHI return','30-day cure and MSA § 14 escalation; return/destruction within 90 days; NIST SP 800-88 Rev. 1; CISO certificate; controlled, annually reassessed retention.','90 days meets both fallback positions and Quantis’s ≥60-day floor. No indefinite backup retention; distinguish required documentation from general PHI.'),
],widths=[1.15,3.05,2.85],font=8)

label('Package-level negotiation guardrails')
bullet('Do not trade away the 10-calendar-day formal notice ceiling, the 2× ACV minimum general cap, the minimum visibility/objection process for PHI subcontractors, the ban on unreviewed Safe Harbor, or the six-year retention boundary without the specified Meridian approvals and Board-level notification where required.')
bullet('Quantis’s internal authority is narrower than the recommended compromise on two material items: it has authorized only 30-day formal breach notice and a 2× ACV General Cap. The proposed 10-day / 3× ACV landing requires Quantis executive-sponsor approval; it is a negotiation ask, not an already-authorized commitment.')
bullet('The MSA independently sets a $25.92M General Cap, $43.2M Super Cap and $10M/$20M cyber-liability limits. Align BAA § 8 with MSA §§ 9–10 and 13; do not inadvertently create additive caps or contradictory insurance requirements.')

h('Summary Concession-Exchange Table',1)
para('The exchanges below show the principal give-and-get for Meridian and Quantis at the recommended landing. Each row is subject to the authority and walk-away notes in the individual provision analysis.')
add_table(['Provision / proposed landing','Meridian gives / gains','Quantis gives / gains','Negotiation posture'],[
('§ 4.1 — 24-hour preliminary alert; formal notice ≤10 calendar days','Gives up 24-hour formal notice and accepts a tiered alert; gains an actionable alert in 24 hours, a fixed formal deadline at its walk-away ceiling, constructive Discovery, rolling supplements, and accelerated subcontractor reporting.','Gives up 30-day formal notice and agrees to report before final forensic closure; gains distinction between raw/routine alerts and a reasonably suspected incident, staged content, and continuing investigation time.','Material approval gap: 10 days is beyond Quantis’s current authority. Emphasize the CAP and the prior 38-day delay; request executive approval.'),
('§ 8 — 3× ACV / $25.92M General Cap; $43.2M Super Cap','Gives up uncapped exposure for ordinary breach claims and broad consequential damages; gains a cap at its fallback maximum, express recovery of direct response costs, BA-attributable OCR fines, heightened cap for culpable conduct, and $10M/$20M insurance.','Gives up 1× opening cap, exclusion of credit monitoring/notification, and complete exclusion of BA-attributable OCR fines; gains defined aggregate limits, consequential/punitive/speculative exclusion (with direct-cost carve-outs), and no additive caps.','3× exceeds Quantis authorized 2× but is its stated ceiling; align to MSA cap structure and request Ramachandran approval. Insurance already matches MSA § 13.1(c).'),
('§ 5 — 30-day notice / 15-business-day objection; annual BA-mediated and breach-triggered audits','Gives up prior written consent, direct routine subcontractor audits, and joint-and-several wording; gains advance visibility, reasoned objection and escalation, equivalent flow-down terms, annual assessment evidence, and a breach-triggered audit.','Gives up 15-day/10-business-day process and no CE audit right; gains deemed consent, no unilateral veto without escalation, mediated audit mechanics, and liability bounded by PHI-related delegated obligations mirrored in the sub-BAA.','Use Nimbus and Crestline as approved incumbents, conditioned on conforming sub-BAAs. Show SOC 2 carve-out makes independent subservice evidence important.'),
('§ 6.1 — Expert Determination; restricted uses; 24-month/event recertification','Gives up a total ban on de-identification and permits limited benchmarking; gains no Safe Harbor, mutual expert roster, documented validation, small-cell controls, a three-customer aggregation floor, no source-data transfer, and surviving use limits.','Gives up Safe Harbor, unrestricted research and commercial reuse, three-year recertification, and unrestricted post-term use; gains internal product improvement, multi-customer benchmarking, and retention of compliant de-identified data post-termination.','Both parties’ walk-aways are avoided. Tie this concession to the September 2022 and April 2024 OCR assistance letters and the SOC 2 Privacy observation.'),
('§ 9 — 30-day cure / 90-day return; controlled backup retention','Gives up 30-day return and a BAA-only convenience termination right; gains 90-day completion, CISO certification, NIST sanitization, annual reassessment, safeguards, and a defined retention ceiling.','Gives up 90-day cure and indefinite PHI retention; gains 30-day cure, a 90-day return window (above its 60-day minimum), an infeasibility path for immutable backups, and post-term use of properly de-identified data under § 6.1.','Strong convergence. Preserve exceptions for immediate protection of PHI and mandatory law; clearly distinguish HIPAA-required records from routine backup copies.'),
],widths=[1.48,1.93,1.93,1.71],font=7.65)

# Provision 1

doc.add_page_break(); h('1. Breach Notification Timing — BAA § 4.1',1)
para('Recommended landing: a 24-hour preliminary alert on a reasonably suspected incident involving Meridian PHI, followed by formal written notice within 10 calendar days of Discovery of a confirmed or reasonably suspected Breach. The notice clock is not deferred until Quantis completes its investigation or makes a final legal determination.')
ladder('Fallback ladder',
       'Opening: written notice within 24 hours of Discovery of a Breach or suspected Breach.  Midpoint: 72-hour formal written notice plus a 24-hour telephonic alert.  Fallback: same tiered 72-hour / 24-hour structure.  Walk-away: formal notice later than 10 calendar days from Discovery.',
       'Opening: formal notice within 60 days of Quantis’s determination that a Breach occurred; no interim alert.  Authorized midpoint/fallback: formal notice within 30 calendar days of Discovery, plus preliminary email alert within 72 hours.  Walk-away: confirmed-Breach formal notice within 24 hours.  Proposed 10-day formal / 24-hour alert is outside present delegated authority and requires Quantis executive approval.')
label('Contract-ready proposed replacement language — §§ 1.6, 4.1 and conforming § 4.2 language')
clause('''Section 1.6 — “Discovery.” “Discovery” means the first day on which Business Associate, or any member of its workforce, agent, or Subcontractor (other than the person committing the Breach), knows of a Breach or of facts that, upon reasonable diligence, would cause a reasonable person to suspect that an unauthorized acquisition, access, use, or disclosure of Covered Entity PHI has occurred. Business Associate shall not delay Discovery pending completion of an investigation, a formal incident classification, or a determination that notification to an Individual is required. Discovery shall be imputed from a Subcontractor in accordance with applicable law and this Agreement. Routine unsuccessful attempts that do not involve facts indicating possible compromise of Covered Entity PHI (such as isolated pings, port scans, or unsuccessful log-in attempts) are not, standing alone, a suspected Breach, but remain subject to Section 4.2.

Section 4.1 — Breach and Suspected Breach Notification. (a) Preliminary Alert. Business Associate shall notify Covered Entity by telephone or secure electronic mail, at the incident-response contacts designated by Covered Entity, within twenty-four (24) hours after Discovery of a Security Incident that Business Associate reasonably suspects may involve unauthorized access to, use, disclosure, acquisition, modification, or destruction of Covered Entity PHI. A telephone alert shall be confirmed by secure email within four (4) hours. The preliminary alert shall state, to the extent then known: the nature and date of the event; the Discovery date and time; PHI categories potentially involved; an initial estimate of affected Individuals or records; containment and mitigation steps; and a contact for follow-up. The alert is preliminary and may be incomplete; incompleteness is not a basis to delay it.

(b) Formal Written Notice. Business Associate shall deliver a formal written notification to Covered Entity without unreasonable delay and in no event later than ten (10) calendar days after Discovery of a confirmed or reasonably suspected Breach of Unsecured PHI. The deadline applies whether or not Business Associate has completed its investigation or confirmed the final scope. The notice shall include, to the extent known, the information required by 45 C.F.R. § 164.410(c), including the identification of each affected Individual (or a clear explanation of what remains unknown and when it will be provided), the date(s) of the Breach and Discovery, the types of Unsecured PHI involved, a description of the event and its likely consequences, and the investigation, mitigation, and prevention measures taken or planned. Business Associate shall provide available information by the deadline and shall not await completion of the affected-Individual list.

(c) Supplements and Cooperation. Business Associate shall supplement the notice as material information becomes available, without unreasonable delay and at least every five (5) calendar days while material information remains outstanding, until the investigation is complete. Business Associate shall preserve relevant evidence and logs, cooperate with Covered Entity’s investigation and risk assessment, and provide information reasonably needed for Covered Entity’s notifications under HIPAA and applicable state law, including N.C. Gen. Stat. § 75-65 and California Civil Code § 1798.82. Covered Entity controls notices to Individuals, OCR, media, and state authorities unless Business Associate is independently required by law to make a notice; in that event Business Associate shall, where legally permitted, give Covered Entity advance notice and coordinate content and timing.

(d) Subcontractors. Business Associate shall ensure that each Subcontractor is contractually required to alert Business Associate within six (6) hours after it becomes aware of a Security Incident reasonably suspected to involve Covered Entity PHI, and to provide continuing information sufficient for Business Associate to meet this Section. Business Associate remains responsible for meeting the deadlines in this Section notwithstanding any Subcontractor’s delay.

Section 4.2 — Security Incident Reporting. In accordance with 45 C.F.R. § 164.314(a)(2)(i)(C), Business Associate shall report to Covered Entity any Security Incident of which it becomes aware. A successful Security Incident, or a credible pattern of attempted incidents that presents a material risk to Covered Entity PHI, shall be reported within twenty-four (24) hours after Discovery, using the preliminary-alert channel and required content in Section 4.1(a). Routine unsuccessful incidents that do not indicate compromise may be reported in quarterly aggregate summaries, delivered within fifteen (15) business days after quarter-end. If an event initially treated as unsuccessful is later reasonably suspected to have involved Covered Entity PHI, the applicable individual notification deadlines begin when the facts giving rise to that reasonable suspicion are known or should be known.''')

rationale('Negotiation rationale, concession logic and talking points',[
('p','Why this is the correct ceiling: Meridian’s prior vendor waited 38 days and OCR identified the absence of a specific deadline and preliminary alerts as a systemic weakness. Meridian’s CAP requires measurable “prompt” notice, including a distinct preliminary alert, and remains active through January 2026. A 10-day formal deadline is the maximum Meridian may accept; a 30-day deadline would repeat the time interval rejected in the prior enforcement record.'),
('bullet','The 24-hour alert is deliberately event-based, not alert-based. Crestline’s 2,300 alerts/month and 94% false-positive rate justify not treating every routine alert as a suspected Breach, but do not justify waiting for a completed forensic review once there are facts reasonably indicating a potential PHI compromise.'),
('bullet','Meridian gives up 24-hour formal notice and accepts staged content with supplements; Quantis gives up its 30-day formal period and a 72-hour first alert. The benefit to Quantis is a realistic triage distinction; Meridian receives prompt notice and an enforceable formal deadline.'),
('bullet','The definition of Discovery prevents an internal “confirmation” decision from resetting the clock. It also aligns the downstream flow-up from Crestline/Nimbus to the BA-to-CE timeline. Formal notice is required within ten days even if details are incomplete; updates follow.'),
('bullet','The HIPAA rule in 45 C.F.R. § 164.410(b) is an outer limit of 60 calendar days and independently requires notice without unreasonable delay. It is not a contractual safe harbor. HITECH, the HIPAA Breach Notification Rule, North Carolina’s § 75-65 and California Civil Code § 1798.82 support prompt coordination and leave ultimate regulator/individual notices to the party legally responsible.'),
('talk','We are not asking Quantis to turn every SOC alert into a reportable breach. We are asking for an early alert when the facts reasonably suggest a PHI event, and a complete written notice by day ten even if the investigation continues.'),
('talk','Please put the response obligation into the Nimbus and Crestline sub-BAAs on a faster upstream clock. Quantis cannot preserve a 24-hour downstream alert if its monitoring or hosting vendors may wait days or weeks to report.'),
('p','Authority note: the 10-day formal deadline is within Meridian’s walk-away but below the position Quantis’s negotiators are presently authorized to offer. Seek Priya Ramachandran’s written approval before representing this as agreed. If Quantis will not approve, do not silently move above 10 days; return to Meridian’s General Counsel and CPO.')])

# Provision 2

doc.add_page_break(); h('2. Indemnification Scope and Caps — BAA § 8',1)
para('Recommended landing: an aggregate $25.92 million General Cap (3× ACV), a $43.2 million Super Cap (TCV) for gross negligence/willful misconduct and directly attributable OCR fines, express treatment of reasonable breach-response costs as direct losses, and cyber coverage of $10 million per occurrence / $20 million aggregate.')
ladder('Fallback ladder',
       'Opening: uncapped indemnity for all Losses.  Midpoint: 3× ACV general cap with 5× ACV ($43.2M) breach-specific exposure and uncapped gross negligence/willful misconduct (Meridian Playbook midpoint).  Fallback: 3× ACV General Cap; TCV Super Cap for BA-attributable OCR fines; $10M/$20M cyber insurance.  Walk-away: General Cap below 2× ACV ($17.28M).',
       'Opening: 1× ACV ($8.64M); third-party direct claims only; broad consequential/punitive/speculative exclusion; CE bears fines; $5M cyber coverage.  Authorized midpoint/fallback: 2× ACV ($17.28M) general; $43.2M Super Cap for gross negligence/willful misconduct; directly attributable OCR fines under Super Cap; credit-monitoring as direct cost; $5M insurance.  Walk-away: cap above 3× ACV or Super Cap above TCV; uncapped liability.  The proposed 3× General Cap and $10M/$20M insurance need executive/insurance confirmation.')
label('Contract-ready proposed replacement language — §§ 8.1, 8.3 and 8.5')
clause('''Section 8.1 — Business Associate Indemnification. Business Associate shall defend, indemnify, and hold harmless Covered Entity, MSHP, and their respective Affiliates, officers, directors, members, managers, employees, and agents (the “CE Indemnitees”) from and against all Losses arising out of or relating to: (a) a Breach or Security Incident caused by Business Associate or a Subcontractor; (b) an unauthorized use or disclosure of PHI, or a violation of the HIPAA Rules or applicable state breach-notification law, by Business Associate or a Subcontractor; (c) Business Associate’s or a Subcontractor’s breach of this Agreement; and (d) a third-party claim arising from the foregoing. Indemnification includes reasonable, documented costs of forensic investigation, containment, remediation, restoration, legally required notifications, call-center operations, credit monitoring and identity-protection services, reasonable external legal and expert fees, and settlements or judgments approved in accordance with Section 8.4. The foregoing incident-response and notification costs are agreed direct Losses and are not excluded as consequential, incidental, indirect, or speculative damages merely because they arise in response to a Breach.

Business Associate shall indemnify the CE Indemnitees for an OCR fine, civil money penalty, or assessment imposed on a CE Indemnitee only to the extent the amount is legally indemnifiable and directly attributable to Business Associate’s or a Subcontractor’s act or omission constituting a breach of this Agreement or the HIPAA Rules, and not to the extent attributable to a CE Indemnitee’s own act, omission, or independent compliance failure. Such indemnification is subject to the Super Cap. No provision requires indemnification or payment of a fine or penalty to the extent prohibited by applicable law.

Section 8.3 — Limitation of Liability. (a) General Cap. The aggregate liability of Business Associate and its Subcontractors under this BAA, including indemnification obligations, for all claims arising out of or relating to this BAA, the MSA, or the same or related facts and circumstances shall not exceed Twenty-Five Million Nine Hundred Twenty Thousand Dollars ($25,920,000) (the “General Cap”), equal to three (3) times ACV. All such liability is aggregated across Business Associate and all Subcontractors and is not multiplied per claim, Individual, or Subcontractor.

(b) Super Cap. The aggregate liability of Business Associate and its Subcontractors for claims arising from Business Associate’s or a Subcontractor’s gross negligence or willful misconduct, and for indemnification of an OCR fine or penalty under Section 8.1, shall not exceed Forty-Three Million Two Hundred Thousand Dollars ($43,200,000) (the “Super Cap”), equal to TCV. The Super Cap is the maximum aggregate liability for the applicable claims, inclusive of amounts paid under the General Cap; it is not additive to the General Cap. Claims not specified in this subsection remain subject to the General Cap.

(c) Damages Exclusion and Express Direct Losses. Except for the direct Losses expressly described in Section 8.1, neither Party shall be liable for punitive, exemplary, speculative, incidental, indirect, or consequential damages, including lost profits, loss of goodwill, or diminution in enterprise value, regardless of the theory of liability. For clarity, reasonable and documented notification, call-center, credit-monitoring, identity-protection, forensic investigation, containment, remediation, data restoration, and regulatory-response costs incurred because of a covered Breach are direct Losses and are not barred by this subsection. No per-record estimate, by itself, establishes damages; recoverable amounts must be reasonable, documented, and causally related to the covered conduct.

(d) No Double Recovery; MSA Coordination. The limits in this Section are aggregate and apply together with the applicable limits in MSA Article 10, including MSA §§ 10.1–10.5. No Loss may be recovered more than once. For PHI-related claims, this Section controls to the extent of any inconsistency with the MSA, and the parties intend the $25,920,000 General Cap and $43,200,000 Super Cap to be consistent with the MSA’s corresponding caps.

Section 8.5 — Cyber Insurance. During the Term and any required extended reporting period under the MSA, Business Associate shall maintain cyber-liability and technology errors-and-omissions coverage with limits of not less than Ten Million Dollars ($10,000,000) per occurrence and Twenty Million Dollars ($20,000,000) aggregate. Coverage shall include, to the extent commercially available and legally insurable, privacy and network-security liability, breach response and notification, forensic investigation, credit monitoring and identity protection, regulatory defense, and fines or penalties where insurable. Business Associate shall provide certificates and renewal evidence as required by MSA Article 13. Insurance is a funding source and does not increase, reduce, or replace the liability limits in this Section.''')

rationale('Negotiation rationale, concession logic and talking points',[
('p','The proposed General Cap is the top of Meridian’s acceptable range and the top of Quantis’s stated walk-away range, while exceeding Quantis’s delegated 2× ACV fallback. At $25.92 million, it aligns with MSA § 10.1 and covers the estimated $2.13 million cost of a 14,200-person event, but remains materially below a theoretical $210 million full-scope scenario. The $43.2 million TCV Super Cap for gross negligence/willful misconduct is a substantial, defined concession from Meridian’s uncapped midpoint and matches Quantis’s authorized Super Cap.'),
('bullet','Meridian gives up uncapped general indemnity, a 5× ACV breach-specific cap, and uncapped heightened-culpability exposure. It also accepts an exclusion for consequential, punitive, and speculative damages generally. In return, it keeps the full 3× ACV ceiling, a TCV Super Cap for the agreed heightened-culpability category, expressly recoverable direct incident-response costs, attribution-based OCR fine indemnity, and a $10M/$20M cyber policy.'),
('bullet','Quantis gains certainty: one aggregate, non-additive cap across the BAA/MSA and subcontractor chain; no per-record multiplier standing alone; defined damages categories; and no punitive/speculative exposure. It gives up its 1× opening cap and its position that CE bears every fine assessed against it.'),
('bullet','Credit monitoring and notification should be characterized as direct, foreseeable response expenses, not remote consequential damages. Naming them in § 8.1 avoids a dispute over labels and keeps the exclusion from defeating the practical purpose of indemnity.'),
('bullet','The OCR fine allocation is fault-based, not blanket shifting. It does not indemnify a CE for its own conduct and applies only to the extent a fine is legally indemnifiable. The ceiling is the TCV Super Cap, as requested, rather than uncapped liability.'),
('bullet','The $10M/$20M insurance term is consistent with the existing MSA § 13.1(c); the BAA clause should align rather than create a second or conflicting obligation. Confirm that Quantis’s redline offer of $5M does not purport to amend the MSA baseline. Insurance proceeds do not enlarge the contractual cap.'),
('talk','We have moved from uncapped exposure to the same $25.92 million General Cap already stated in the MSA. In exchange, the losses that actually fund breach response—notice, forensics, and credit monitoring—must remain recoverable as direct costs.'),
('talk','We accept a TCV ceiling for gross negligence/willful misconduct and attributable OCR fines. Quantis receives a real ceiling, while Meridian receives an elevated layer for the most serious conduct.'),
('p','Authority note: 3× ACV is Meridian’s fallback and Quantis’s ceiling, but above its authorized fallback. Seek executive approval. Verify the scope of § 8.5 with Quantis’s broker and conform any additional-insured language to MSA § 13.2. Avoid presenting per-record estimates as automatic damages; use them only to explain risk magnitude.')])

# Provision 3

doc.add_page_break(); h('3. Subcontractor Flow-Down Obligations — BAA § 5',1)
para('Recommended landing: identify Nimbus and Crestline as approved incumbents subject to conforming sub-BAAs; 30-day advance notice for new PHI subcontractors; a 15-business-day objection window and executive escalation; materially equivalent HIPAA flow-downs; annual BA-mediated assessment and breach-triggered audit; Quantis remains accountable for subcontractor performance within the delegated PHI services.')
ladder('Fallback ladder',
       'Opening: prior written consent; direct audit rights; joint-and-several liability.  Midpoint: 30-day notice, 15-business-day objection, executive escalation, annual BA-mediated audit.  Fallback: 30-day notice with deemed consent after 15 business days; annual audit through BA, breach-triggered audit (CE pays on-site costs); BA liable for subcontractor acts within the scope of mirrored Sub-BAA obligations.  Walk-away: Quantis may not engage subcontractors at sole discretion without CE notice/input.',
       'Opening: sole discretion and post-engagement notice; commercially reasonable flow-downs; liability limited to scope of Sub-BAA; no CE audit.  Authorized midpoint/fallback: 15-day advance notice; deemed consent after 10 business days; executive escalation (no unilateral veto); BA-mediated annual assessment and breach-triggered audit; liability within scope of Sub-BAA.  Walk-away: CE unilateral veto without escalation.  The proposed 30-day/15-business-day process is a Meridian fallback, slightly more protective than Quantis’s delegated process; agree the escalation route expressly.')
label('Contract-ready proposed replacement language — §§ 5.1 and 5.3–5.7')
clause('''Section 5.1 — Approved and New Subcontractors. Covered Entity approves, subject to this Section, Nimbus Cloud Infrastructure, LLC (IaaS; Ashburn, Virginia; existing Sub-BAA dated March 2024) and Crestline Security Services, Inc. (MDR/security monitoring; Columbia, Maryland; existing Sub-BAA dated June 2024) as of the Effective Date. Within thirty (30) days after the Effective Date, Business Associate shall provide Covered Entity copies of the applicable Sub-BAAs, which may be redacted only for unrelated pricing or proprietary terms that do not bear on PHI protection, and shall amend them as necessary to satisfy Section 5.4. No Subcontractor may access Covered Entity PHI until a compliant Sub-BAA is in effect.

Before engaging a new Subcontractor, or materially changing an existing Subcontractor’s access to PHI, Business Associate shall give Covered Entity at least thirty (30) calendar days’ advance written notice. The notice shall identify the Subcontractor and its location; describe its services, PHI access, and data-storage/processing locations; summarize its security assurance materials; and confirm that a Sub-BAA satisfying Section 5.4 will be executed before access begins. Covered Entity may object in writing, with reasonable grounds relating to privacy, security, legal compliance, or material risk to PHI, within fifteen (15) business days after receipt of complete notice. If no timely objection is made, consent is deemed granted at the end of that period.

If Covered Entity timely objects, the Parties’ privacy/compliance leads shall confer promptly and in good faith. If unresolved within five (5) business days, the objection shall be escalated to Renata Voss and Priya Ramachandran, or their successors, for resolution within ten (10) business days. If still unresolved, either Party may invoke MSA § 14. Quantis shall not provide PHI access to the proposed Subcontractor while the objection is pending, but may propose a substitute or continue the existing arrangement. This process is not a unilateral veto: the objection must state reasonable grounds and is subject to prompt executive escalation and the MSA dispute process.

Section 5.4 — Sub-BAA Flow-Down. Before any Subcontractor creates, receives, maintains, or transmits PHI, Business Associate shall execute a written Sub-BAA requiring that Subcontractor to comply with the restrictions and conditions applicable to Business Associate under this Agreement, to the extent applicable to the delegated function, as required by 45 C.F.R. § 164.504(e)(2)(ii)(D). Each Sub-BAA shall contain materially equivalent, no-less-protective obligations addressing at minimum: (a) incident and Breach reporting on an accelerated upstream schedule sufficient to enable Business Associate to meet Section 4.1 (including an alert to Business Associate within six (6) hours after awareness of a reasonably suspected incident involving Covered Entity PHI); (b) safeguards consistent with Article 3, the HIPAA Security Rule, and the NIST SP 800-66 Rev. 2 baseline in MSA Exhibit C; (c) return or destruction of PHI consistent with Section 9.3, including NIST SP 800-88 Rev. 1 sanitization and certification; (d) permitted-use, minimum-necessary, and de-identification restrictions consistent with Articles 2 and 6; (e) cooperation with investigations and annual assessments; and (f) appropriate records access for Covered Entity and the Secretary. Business Associate shall monitor each Subcontractor, document annual compliance assessments, and provide a summary of each assessment and material remediation to Covered Entity within thirty (30) days after completion. Business Associate shall ensure that applicable complementary user-entity and subservice-organization controls identified in Quantis’s SOC 2 Type II report are addressed and that current assurance reports or equivalent evidence are reviewed.

Section 5.5 — Subcontractor Assessments and Audit. Business Associate shall exercise its audit and assessment rights under each Sub-BAA at least annually and provide Covered Entity a written summary of the scope, material findings, and remediation status within thirty (30) days after completion. Covered Entity may request an on-demand assessment of a Subcontractor following a Breach involving that Subcontractor. Business Associate shall facilitate the assessment, obtain and provide relevant records, and coordinate access. If an on-site component is reasonably necessary to investigate the Breach or validate remediation, Covered Entity may conduct it through Business Associate on reasonable notice, subject to reasonable protections for other customers’ confidential information and system security; Covered Entity shall pay reasonable incremental on-site costs. Nothing in this Section limits Covered Entity’s or the Secretary’s access rights under applicable law.

Section 5.6 — Business Associate Responsibility. Business Associate remains responsible to Covered Entity for each Subcontractor’s performance and acts or omissions relating to PHI or the services delegated under the Sub-BAA, to the same extent as if performed by Business Associate, subject to the applicable aggregate caps in Section 8.3. The scope of this responsibility is coextensive with the Sub-BAA obligations that mirror this Agreement and the delegated PHI-related services; it is not avoided because Business Associate failed to include or enforce a required flow-down. No separate or additional cap applies to Subcontractor claims.''')

rationale('Negotiation rationale, concession logic and talking points',[
('p','This clause answers both regulatory and operational concerns. Section 164.504(e)(2)(ii)(D) requires the BA to ensure downstream handlers agree to the same applicable restrictions and conditions. Meridian’s CAP specifically resulted from inadequate subcontractor visibility and requires documented vendor oversight. Quantis’s SOC 2 Type II report uses a carve-out for Nimbus and Crestline: the auditor’s unqualified opinion does not extend to those subservice organizations, so review of their evidence and annual assessment through Quantis matters.'),
('bullet','Meridian gives up direct routine audit rights, unconditional consent, and unlimited joint-and-several exposure. It receives a 30-day notice window, reasoned objection, deemed consent only after 15 business days, executive escalation, annual assessment results, event-triggered audit, and substantive accountability for delegated PHI work.'),
('bullet','Quantis gets a defined objection process and deemed consent, no unreviewable veto, BA-mediated annual assessments, CE-paid on-site costs, and a bounded scope of subcontractor accountability subject to the shared caps. Meridian does not seek liability for unrelated subcontractor conduct.'),
('bullet','Nimbus hosts the platform and PHI infrastructure; Crestline analyzes logs that can contain PHI metadata. Both are known and can be approved now, but their legacy March/June 2024 sub-BAAs must be conformed to the negotiated 10-day/24-hour reporting architecture and 90-day return/destruction clause.'),
('bullet','The six-hour upstream incident alert is intentionally shorter than Quantis’s 24-hour downstream alert so the chain has time to act. The flow-down must be contractual, not merely “commercially reasonable efforts.” Annual review must account for the SOC 2 complementary-control carve-out and obtain the subservice reports or equivalent evidence.'),
('talk','We are not asking for a direct, unrestricted audit of a shared cloud or MDR environment every year. Quantis will exercise the rights it has, provide an annual evidence package, and facilitate a focused audit if a Breach occurs.'),
('talk','We will not accept an invisible subcontractor chain. If a proposed vendor is objected to for a stated privacy or security reason, the sponsors can resolve the question promptly; if not resolved, the MSA escalation path applies.'),
('p','Implementation note: the notice period and deemed-consent interval are at Meridian’s fallback. Quantis’s current authorized fallback is 15 calendar days / 10 business days. The 30-day/15-business-day term is within Meridian’s risk appetite but may require Quantis executive approval or agreement to use the proposed timeline specifically for PHI subprocessors. Do not let “deemed consent” shorten the full 30-day notice period for commencement.')])

# Provision 4

doc.add_page_break(); h('4. De-Identification Standards and Permitted Uses — BAA § 6.1',1)
para('Recommended landing: expert-only de-identification with a mutually agreed list of at least three qualified experts, auditable documentation, 24-month and event-triggered recertification, narrow internal product improvement and thresholded aggregate benchmarking, and post-termination restrictions on permitted uses.')
ladder('Fallback ladder',
       'Opening: no BA de-identification absent CE’s case-specific written consent.  Midpoint: Expert Determination only, CE approval of expert, 24-month recertification, internal product improvement only.  Fallback: Expert Determination and approved list of ≥3; 24-month/event recertification; internal product improvement plus aggregated benchmarking from ≥3 unaffiliated customers; no sale/license/transfer; audit and post-termination restrictions.  Walk-away: Safe Harbor without CE involvement.',
       'Opening: Safe Harbor or Expert Determination at BA’s choice; unrestricted uses (product, benchmarking, research); recertification every 3 years.  Authorized midpoint: Expert Determination only; mutually pre-approved list of ≥3 candidates (Quantis selects per dataset); internal improvement plus aggregate benchmarking from ≥3 unaffiliated customers; no sale/license/transfer; 3-year recertification.  Authorized fallback: same, but 24 months plus event triggers; same post-term use restrictions.  Walk-away: total prohibition on all de-identification.  Proposed clause stays inside both parties’ substantive walk-away lines.')
label('Contract-ready proposed replacement language — § 6.1')
clause('''Section 6.1 — De-Identification; Permitted Uses of De-Identified Data. (a) Method and Expert Roster. Business Associate may de-identify Covered Entity PHI only by the Expert Determination method in 45 C.F.R. § 164.514(b)(1), and only after a qualified, independent expert has applied generally accepted statistical and scientific principles and methods and documented that the risk is very small that the information could be used, alone or in combination with other reasonably available information, by an anticipated recipient to identify an Individual. Safe Harbor under § 164.514(b)(2) shall not be used for Covered Entity PHI. Within sixty (60) days after the Effective Date, the Parties shall mutually approve and maintain a roster of at least three (3) qualified experts. Business Associate may select an expert from the roster for a particular determination, provided the expert is independent and has no material conflict of interest. A replacement or additional expert may be added by mutual written agreement. If the roster has fewer than three available experts, no new de-identification may occur until the roster is restored.

(b) Risk controls and documentation. Each determination shall evaluate the dataset and anticipated recipient, reasonably available external data, geographic and other quasi-identifiers, and small-cell-size risks, including cells with fewer than eleven (11) individuals. The expert shall require appropriate suppression, aggregation, generalization, or complementary suppression where needed to meet the “very small” risk standard. Business Associate shall maintain a centralized, version-controlled de-identification registry documenting each dataset and determination, the expert’s qualifications, methodology, assumptions, risk analysis, cell-size and geographic-data review, suppression measures, conclusion, and recertification history. Business Associate shall provide Covered Entity the written determination and supporting summary (redacted only for unrelated trade secrets) within ten (10) business days after completion and upon reasonable audit request. Documentation shall be retained for the period required by applicable law, including 45 C.F.R. § 164.530(j)(2).

(c) Recertification. Business Associate shall obtain a new Expert Determination for each dataset at least once every twenty-four (24) months after the preceding determination and before any use following a material change. Earlier recertification is required upon: (i) a material change in the methodology, platform, or suppression/generalization rules; (ii) a twenty percent (20%) or greater change in the number of unique records in the dataset; (iii) identification of a new reasonably available dataset, technique, or other factor that materially increases re-identification risk; or (iv) material change in applicable law or authoritative regulatory guidance. Business Associate shall suspend the affected use until the expert completes a new determination if a trigger indicates the prior determination may no longer be reliable.

(d) Permitted uses and restrictions. Subject to subsections (a)–(c), Business Associate may use properly De-Identified Data derived from Covered Entity PHI only for: (i) Business Associate’s internal product improvement, testing, validation, and enhancement of the QuantisPulse Platform; and (ii) creation of aggregate benchmarking results combined with data from at least three (3) unaffiliated customers. Benchmark results must not identify an Individual or Covered Entity, permit singling out or disaggregation of Covered Entity’s contribution, or disclose a cell containing fewer than eleven (11) individuals. Business Associate shall not sell, license, sublicense, or transfer the underlying De-Identified Data or dataset to a third party, or permit a third party to access it. Business Associate may provide only aggregate benchmark reports to customers in the ordinary course of its services, provided the reports do not disclose or enable reconstruction of the underlying data. No use for external research, publication, advertising, marketing, or any other purpose is permitted without Covered Entity’s prior written consent. Business Associate shall not attempt to re-identify De-Identified Data or contact an Individual based on it.

(e) Post-termination. Properly De-Identified Data is not PHI under 45 C.F.R. § 164.514 and need not be returned or destroyed under Section 9.3. Notwithstanding that status, after expiration or termination Business Associate’s retention and use of De-Identified Data derived from Covered Entity PHI remain subject to the permitted-use, no-transfer, recertification, documentation, and no-reidentification restrictions in this Section 6.1(c) and (d), for so long as Business Associate retains or uses such data. If a dataset ceases to satisfy § 164.514, it shall be treated as PHI immediately and handled under this Agreement.''')

rationale('Negotiation rationale, concession logic and talking points',[
('p','The two OCR technical-assistance letters are directly relevant, though neither is a finding of violation: the September 2022 letter addressed Safe Harbor geographic elements, including ZIP-code and county-level detail; the April 2024 follow-up recommended Expert Determination for higher-risk outputs, including small cells under n<11. The SOC 2 Type II Privacy observation identified documentation gaps in the validation process. Expert-only use, a registry, and risk-specific cell controls are therefore tailored, defensible measures—not a claim that Quantis violated HIPAA.'),
('bullet','Meridian gives up its preferred total prohibition and allows internal product improvement and multi-customer aggregate benchmarking. Quantis gives up Safe Harbor, unrestricted research, unrestricted onward commercialization, three-year-only review, and unrestricted post-termination use. The expert roster preserves Quantis’s day-to-day selection from pre-approved candidates while giving Meridian meaningful joint input.'),
('bullet','The three-unaffiliated-customer threshold and ban on source-dataset transfer reduce the risk that a benchmark can be reverse-engineered to Meridian. The clause allows aggregate benchmark reports to be furnished to customers, but not sale, licensing, or transfer of the underlying data. Research and publication remain outside the permitted uses unless separately agreed.'),
('bullet','Twenty-four months splits the annual and triennial positions; event triggers protect against material data, method, platform, and external-risk changes. The expert must assess n<11 cohorts and geographic/quasi-identifiers; suppression is a control, not a claim that HIPAA independently mandates a universal n=11 threshold.'),
('bullet','The de-identification documentation duty directly addresses the SOC 2 Privacy observation’s recommendation for a consolidated validation registry. The written expert determination and audit-accessible history support Meridian’s CAP vendor assessment obligations and provide evidence for future OCR review.'),
('talk','Quantis keeps a genuine utility right: internal product improvement and aggregate benchmarking across at least three unaffiliated customers. The trade is that use begins only after a qualified expert documents the § 164.514(b)(1) determination and the restrictions continue after termination.'),
('talk','The 2022 and 2024 OCR letters are technical assistance, not enforcement findings. The proposed term is a proactive, engagement-specific control that answers the issues OCR raised without treating the letters as an admission of noncompliance.'),
('p','Cross-reference note: the BAA’s current draft has a general prohibition in § 6.1. Replace it with this complete section and conform any references in §§ 2.4, 2.6, 9.4 and 9.5. Use the defined term “De-Identified Data” consistently. Preserve § 164.514’s legal test; do not contractually deem data de-identified if it fails the regulation.')])

# Provision 5

h('5. Termination and Return/Destruction of PHI — BAA § 9',1)
para('Recommended landing: 30-day cure after specific notice, with MSA § 14 escalation before ordinary termination for cause; return or destroy PHI within 90 days; NIST SP 800-88 Rev. 1 sanitization and CISO certification; narrowly defined infeasibility retention with annual reassessment, safeguards and a six-year outer limit; de-identified data governed by § 6.1 after termination.')
ladder('Fallback ladder',
       'Opening: 30-day cure / 30-day convenience termination; return/destruction in 30 days, sworn officer certificate, no retention.  Midpoint: 30-day cure with MSA escalation; 90-day return/destruction, CISO certificate, limited infeasibility retention.  Fallback: same 90 days plus NIST SP 800-88 Rev. 1, annual retention certification, BAA survival and six-year maximum.  Walk-away: PHI retention exceeding six years following termination (subject to mandatory law).',
       'Opening: 90-day cure; 180-day return/destruction; indefinite retention of encrypted backup copies subject to BAA; de-identified data unrestricted.  Authorized midpoint: 30-day cure; 120-day return; CISO certificate and BAA survival for retained PHI.  Authorized fallback: 90-day return/destruction; NIST SP 800-88 Rev. 1; CISO certificate; six-year maximum retention; post-term de-identification subject to § 6 restrictions.  Walk-away: return/destruction period under 60 days.  The proposed 30-day cure and 90-day return meet the shared/fallback landing and Quantis’s minimum return window.')
label('Contract-ready proposed replacement language — §§ 9.2(b)–(c), 9.3–9.5')
clause('''Section 9.2(b) — Termination for Material Breach. Either Party may terminate this Agreement for the other Party’s material breach if the breaching Party fails to cure the breach within thirty (30) calendar days after receiving written notice describing the breach in reasonable detail and the action required to cure it. Before exercising termination for cause, the Parties shall use the escalation and mediation procedures in MSA § 14, including escalation to Renata Voss and Priya Ramachandran, as applicable. Such procedures shall be commenced promptly and shall not extend the thirty (30)-day cure period unless the Parties agree in writing. No cure period or dispute process shall delay suspension of PHI access, injunctive relief, a report to the Secretary, or other action reasonably necessary to protect PHI or comply with law. A breach that is not reasonably capable of cure may be terminated upon written notice. Nothing in this Section limits Covered Entity’s termination rights under 45 C.F.R. § 164.504(e) or requires it to continue an arrangement where termination is legally or operationally necessary.

Section 9.3 — Return or Destruction. Upon expiration or termination of the MSA or this Agreement, Business Associate shall, at Covered Entity’s written election, return or destroy all PHI received from or created on behalf of Covered Entity, including PHI held by each Subcontractor, within ninety (90) calendar days after the effective date. Business Associate shall not use PHI during the transition except as necessary to provide transition services, return the data, or comply with Section 9.4. If Covered Entity does not make an election, Business Associate shall destroy the PHI. Electronic media sanitization shall comply with NIST SP 800-88 Rev. 1, using the clear, purge, or destroy method appropriate to the media and sensitivity of the PHI. Business Associate shall obtain corresponding certifications from its Subcontractors.

Within thirty (30) calendar days after completing return or destruction, and in all events no later than one hundred twenty (120) calendar days after termination, Business Associate’s Chief Information Security Officer (CISO) shall deliver a written certificate identifying the categories and approximate volume of PHI returned, destroyed, or retained under Section 9.4; the date and sanitization method; the systems, media, and Subcontractors covered; and any exception and its basis. The CISO shall certify after reasonable inquiry that all other PHI has been returned or destroyed in accordance with this Section.

Section 9.4 — Limited Retention Where Return or Destruction Is Infeasible or Required by Law. Business Associate may retain PHI after the period in Section 9.3 only to the extent return or destruction is technically infeasible for encrypted, immutable backup or disaster-recovery media, or retention is Required by Law. Retention is not permitted merely for convenience, product development, ordinary analytics, or general archival purposes. Within the Section 9.3 certification, the CISO shall identify the specific media or legal requirement, the PHI categories and approximate volume, the reason selective deletion is infeasible, encryption and access controls, the expected destruction date, and why a less-retentive alternative is not reasonably available.

PHI retained on backup media shall remain encrypted, segregated from active production use, inaccessible for ordinary processing, and subject to all BAA safeguards, minimum-necessary restrictions, breach reporting, and Subcontractor flow-down obligations. Business Associate may access such PHI only for disaster recovery, integrity testing that cannot reasonably avoid the PHI, or as Required by Law. If restored, the PHI shall be re-isolated and returned or destroyed under this Agreement. Business Associate’s CISO shall reassess feasibility and certify the status to Covered Entity annually, and Business Associate shall destroy the retained backup PHI as soon as technically feasible and in no event later than six (6) years after termination, unless nonwaivable law requires a longer period.

PHI contained in documentation that Business Associate is legally required to retain under 45 C.F.R. § 164.530(j)(2) may be retained only for the applicable mandatory period—six (6) years from creation or the date the documentation last was in effect, whichever is later—and only in the minimum scope required. Such required documentation shall remain protected under this Agreement and shall be destroyed when the retention period expires, unless nonwaivable law requires otherwise. Section 164.530(j)(2) is a documentation-retention rule and does not authorize indefinite retention of all PHI or general backup copies.

Section 9.5 — Survival; De-Identified Data. The BAA’s obligations concerning safeguarding, use and disclosure restrictions, incident and Breach reporting, cooperation, audit, and indemnification survive for as long as Business Associate or a Subcontractor retains PHI under this Agreement. Survival ends when the PHI is returned or destroyed. Properly De-Identified Data is governed after termination by BAA § 6.1(c) and (d), including its permitted-use, no-transfer, recertification, documentation, and no-reidentification restrictions; it is not PHI subject to the return/destruction requirement unless it ceases to satisfy 45 C.F.R. § 164.514.''')

rationale('Negotiation rationale, concession logic and talking points',[
('p','This is the strongest convergence point. The 30-day cure position and 90-day return/destruction period reflect the parties’ stated fallback convergence. Ninety days is commercially supportable for approximately 38 TB across production, staging, Nimbus-hosted infrastructure and backups, and it remains above Quantis’s 60-day walk-away floor.'),
('bullet','Meridian gives up the 30-day return window, sworn officer certification, no-retention opening, and an unqualified BAA-only convenience right. It gains the 90-day deadline, CISO certification, NIST SP 800-88 Rev. 1, downstream certificates, annual reassessment, limits on backup use, six-year maximum and continuing BAA protection.'),
('bullet','Quantis gives up a 90-day cure period, 180-day return, and indefinite retention. It gains 30 days to cure, 90 days to complete a complex transition, and a narrow exception for genuinely infeasible encrypted backups and legally required records. The exception is evidenced and annually revisited, not a blanket archive right.'),
('bullet','MSA § 14 supplies the negotiation/escalation structure. Ordinary termination for cause should follow operational and executive escalation/mediation, but process must not delay urgent containment, injunctive relief, mandatory reporting, or action needed to protect PHI. This preserves the CE’s authority under § 164.504(e).'),
('bullet','NIST SP 800-88 Rev. 1 provides a recognized basis for sanitizing electronic media. CISO certification makes the process auditable without requiring a sworn statement. Requiring each sub-BAA to align with § 9.3 is necessary because Nimbus hosts the data and the PHI copies may exist outside Quantis’s direct systems.'),
('bullet','Do not conflate § 164.530(j)(2) with a blanket six-year right to retain PHI: it requires retention of specified HIPAA documentation for six years from creation or last-effective date. The clause permits only minimum necessary PHI embedded in required documentation for that period; it caps ordinary backup-infeasibility retention at six years after termination and requires annual CISO reassessment.'),
('talk','The transition window is 90 days, not 30; the exception applies only where selective removal is genuinely infeasible. Quantis must tell us what remains, why it cannot be removed, how it is protected, and when it will be destroyed.'),
('talk','Properly de-identified data can remain useful to Quantis after termination, but the negotiated § 6.1 permitted-use and no-transfer restrictions survive. Identifiable PHI does not become an indefinite product asset simply because it sits in a backup.'),
('p','Drafting caution: the BAA currently grants a broad CE termination-for-convenience right and Quantis’s redline proposes mutual 90-day convenience termination. The requested compromise concerns a 30-day cure period; do not accidentally preserve a unilateral convenience right unless the principals affirmatively decide to retain it. Any MSA termination right and the BAA’s HIPAA-required termination rights remain governed by their respective provisions.')])

# Closing crosswalk

doc.add_page_break(); h('Cross-Provision Regulatory and Operational Crosswalk',1)
add_table(['Requirement / authority','Where addressed','Negotiation consequence'],[
('HIPAA Privacy/Security Rules; HITECH §§ 13401–13411','§§ 4.1, 5, 6.1, 8, 9','BA direct obligations and appropriate safeguards remain; the clauses allocate contractual risk without purporting to limit statutory duties.'),
('45 C.F.R. §§ 164.400–414; § 164.410(b), (c)','§ 4.1','24-hour preliminary alert; formal notice by day 10; incomplete information is supplemented. The 60-day rule is an outer limit, not the negotiated target.'),
('45 C.F.R. § 164.314(a)(2)(i)(C)','§§ 4.2, 5.4','Security Incident reports required; routine unsuccessful attempts may be aggregated, while successful or materially concerning incidents are escalated promptly.'),
('N.C. Gen. Stat. § 75-65; Cal. Civ. Code § 1798.82','§ 4.1(d)','Prompt notice and cooperation preserve state-law timetables; the party with legal notice duty remains responsible, with coordination to avoid inconsistent notices.'),
('45 C.F.R. § 164.504(e)(2)(ii)(D)','§§ 5.1, 5.4–5.6','Subcontractors sign written flow-downs with the same applicable restrictions and conditions; BA remains accountable for PHI services delegated.'),
('NIST SP 800-66 Rev. 2; SOC 2 complementary controls','§ 5.4–5.5','Flow-down security baseline and annual assessment; obtain current evidence from Nimbus and Crestline because their controls are carved out of Quantis’s SOC opinion.'),
('45 C.F.R. § 164.514(a), (b)(1), (c)','§ 6.1','Expert Determination only; documented risk assessment, qualified expert, small-cell/geographic controls, and no re-identification.'),
('OCR technical-assistance letters (Sept. 2022 / Apr. 2024); SOC 2 Privacy observation','§ 6.1(b)–(c)','Controls are responsive to geography, n<11 risk, and validation-documentation concerns; the letters are technical assistance, not findings of violation.'),
('45 C.F.R. § 164.504(e)(2)(ii)(I)','§§ 9.3–9.5','Return or destroy on termination; if infeasible, preserve protections and limit use to purposes that make return/destruction infeasible.'),
('45 C.F.R. § 164.530(j)(2)','§ 9.4','Retain only required HIPAA documentation for six years from creation or last effective date; not a blanket PHI-retention authorization.'),
('NIST SP 800-88 Rev. 1','§ 9.3–9.4','Sanitize appropriate media and certify return, destruction, and narrow exceptions.'),
('MSA §§ 10, 13, 14','§§ 5, 8, 9','Avoid cap/insurance conflict; use executive escalation/mediation for disputes and align the BAA to the MSA’s aggregate caps and insurance baseline.'),
],widths=[2.2,1.2,3.55],font=7.9)

h('Executive Session: Recommended Order and Guardrails',1)
numbered('Start with breach notification. Lead with the CAP history and tiered structure; resolve the trigger, upstream flow-down, and written 10-day ceiling before negotiating ancillary content. Do not agree to a confirmation-based Discovery definition.')
numbered('Resolve the financial architecture as a package: $25.92M General Cap, $43.2M Super Cap, direct breach-response Losses, attributable OCR fines subject to law and the Super Cap, and the MSA-matched $10M/$20M insurance obligation. Confirm executive authorization for the 3× cap and insurance evidence.')
numbered('Use the subcontractor package to demonstrate practical oversight rather than control: approve Nimbus/Crestline subject to conforming sub-BAAs, give 30-day notice for future PHI vendors, use the 15-business-day objection window and sponsor escalation, and document annual assessments.')
numbered('Trade the de-identification prohibition for rigor and constrained utility: Expert Determination, mutual expert roster, 24-month/event recertification, registry, ≥3-customer aggregate benchmarks, no source-data transfer, and surviving restrictions.')
numbered('Close termination on the agreed 30-day cure and 90-day return period. Set annual CISO reassessment and a hard end point for infeasible backup retention; preserve only minimum information required by law.')

label('Open approvals before communicating terms')
bullet('Quantis: obtain Priya Ramachandran approval for formal notice within 10 days (its authority currently bottoms at 30 days) and 3× ACV General Cap (its authorized fallback is 2× ACV).')
bullet('Meridian: obtain written General Counsel/CPO approval for any movement beyond the listed fallback ladders; walk-away concessions require Board-level notification under the Playbook.')
bullet('Quantis broker: confirm policy availability, limits, exclusions, named-insured/AI wording, regulatory fine insurability, and certificates; the MSA already recites $10M/$20M cyber E&O.' )
bullet('Implementation: obtain/compare Nimbus and Crestline Sub-BAAs; confirm accelerated incident reporting and 90-day data disposition can be amended before PHI access; verify contact details and secure incident-response channels before the July 1, 2025 go-live.')

h('Key References',1)
para('HIPAA Privacy Rule, 45 C.F.R. Part 160 and Part 164, Subparts A and E; HIPAA Security Rule, 45 C.F.R. Part 164, Subparts A and C; Breach Notification Rule, 45 C.F.R. §§ 164.400–414; 45 C.F.R. §§ 164.314(a)(2)(i)(C), 164.404(a)(2), 164.410(b)–(c), 164.504(e), 164.514, and 164.530(j)(2); HITECH Act §§ 13401–13411; N.C. Gen. Stat. § 75-65; California Civil Code § 1798.82; NIST SP 800-66 Rev. 2; NIST SP 800-88 Rev. 1; MSA-2025-MHP-QDS-0714 §§ 10, 13–14.')
para('This memorandum is a negotiation aid, not a final legal opinion. Final BAA language should be checked against the executed MSA, current law, defined terms, and the parties’ approved authority. No statement in this document amends either agreement.',style='Small Note')

# Keep tables from splitting rows where possible
for table in doc.tables:
    for row in table.rows:
        trPr=row._tr.get_or_add_trPr(); cant=OxmlElement('w:cantSplit'); trPr.append(cant)

# document properties
doc.core_properties.title='Proposed Compromise BAA Terms and Negotiation Rationale'
doc.core_properties.subject='BAA-2025-MHP-QDS-0714 — Five contested provisions'
doc.core_properties.author='Meridian Health Partners — Office of General Counsel'
doc.core_properties.keywords='Privileged, BAA, HIPAA, Quantis, Meridian'

doc.save(OUT)
print(OUT)
