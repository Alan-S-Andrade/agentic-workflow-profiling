from docx import Document
from docx.shared import Inches, Pt, RGBColor
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.enum.table import WD_TABLE_ALIGNMENT, WD_CELL_VERTICAL_ALIGNMENT
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.enum.section import WD_SECTION
from docx.enum.style import WD_STYLE_TYPE
from docx.enum.text import WD_BREAK

OUT='/workspace/output/compliance-gap-analysis-memo.docx'
doc=Document()
sec=doc.sections[0]
sec.top_margin=Inches(.72); sec.bottom_margin=Inches(.72); sec.left_margin=Inches(.78); sec.right_margin=Inches(.78)
sec.header_distance=Inches(.32); sec.footer_distance=Inches(.34)

# Theme / styles
styles=doc.styles
normal=styles['Normal']; normal.font.name='Aptos'; normal.font.size=Pt(9.5); normal.font.color.rgb=RGBColor(36,45,56)
normal.paragraph_format.space_after=Pt(5); normal.paragraph_format.line_spacing=1.08
for stylename,size,color in [('Title',22,'17365D'),('Heading 1',15,'17365D'),('Heading 2',11.5,'1F4E79'),('Heading 3',10,'365F91')]:
    s=styles[stylename]; s.font.name='Aptos Display' if stylename!='Heading 3' else 'Aptos'; s.font.size=Pt(size); s.font.bold=True; s.font.color.rgb=RGBColor.from_string(color)
    s.paragraph_format.keep_with_next=True
    s.paragraph_format.space_before=Pt(11 if stylename!='Title' else 0); s.paragraph_format.space_after=Pt(5)
# custom small
if 'Small Note' not in styles:
    s=styles.add_style('Small Note', WD_STYLE_TYPE.PARAGRAPH)
    s.font.name='Aptos'; s.font.size=Pt(8); s.font.italic=True; s.font.color.rgb=RGBColor(95,105,115)
    s.paragraph_format.space_after=Pt(4)

# header/footer
header=sec.header
p=header.paragraphs[0]; p.alignment=WD_ALIGN_PARAGRAPH.RIGHT
r=p.add_run('CONFIDENTIAL  |  PRE-CLOSING COMPLIANCE REVIEW'); r.bold=True; r.font.name='Aptos'; r.font.size=Pt(8); r.font.color.rgb=RGBColor(93,105,117)
footer=sec.footer
p=footer.paragraphs[0]; p.alignment=WD_ALIGN_PARAGRAPH.CENTER
r=p.add_run('Lumenix / Veridian Merger  •  Compliance Gap Analysis  |  '); r.font.size=Pt(8); r.font.color.rgb=RGBColor(100,110,120)
fld=OxmlElement('w:fldSimple'); fld.set(qn('w:instr'),'PAGE'); p._p.append(fld)

def shade(cell, fill):
    tcPr=cell._tc.get_or_add_tcPr(); shd=OxmlElement('w:shd'); shd.set(qn('w:fill'),fill); tcPr.append(shd)
def set_cell_text(cell, text, bold=False, color=None, size=8.2):
    cell.text=''
    p=cell.paragraphs[0]; p.paragraph_format.space_after=Pt(1); p.paragraph_format.line_spacing=1.0
    r=p.add_run(text); r.bold=bold; r.font.name='Aptos'; r.font.size=Pt(size)
    if color: r.font.color.rgb=RGBColor.from_string(color)
    cell.vertical_alignment=WD_CELL_VERTICAL_ALIGNMENT.CENTER

def set_repeat_table_header(row):
    trPr=row._tr.get_or_add_trPr(); tblHeader=OxmlElement('w:tblHeader'); tblHeader.set(qn('w:val'),'true'); trPr.append(tblHeader)
def add_bullet(text, level=0):
    p=doc.add_paragraph(style='List Bullet' if level==0 else 'List Bullet 2'); p.paragraph_format.space_after=Pt(2); p.paragraph_format.left_indent=Inches(.22+level*.18); p.paragraph_format.first_line_indent=Inches(-.12)
    p.add_run(text); return p
def add_labeled(label, text):
    p=doc.add_paragraph(); p.paragraph_format.space_after=Pt(4)
    r=p.add_run(label+' '); r.bold=True; r.font.color.rgb=RGBColor(31,78,121)
    p.add_run(text); return p

def issue(num,title,priority,agreement,evidence,gap,action):
    h=doc.add_heading(f'{num}. {title}', level=2)
    # priority pill inline in heading-like paragraph
    add_labeled('Priority:', priority)
    add_labeled('Agreement:', agreement)
    add_labeled('Record:', evidence)
    add_labeled('Assessment:', gap)
    add_labeled('Before Closing:', action)

# Cover heading
p=doc.add_paragraph(); p.paragraph_format.space_after=Pt(2)
r=p.add_run('COMPLIANCE GAP ANALYSIS'); r.bold=True; r.font.name='Aptos Display'; r.font.size=Pt(22); r.font.color.rgb=RGBColor(23,54,93)
p=doc.add_paragraph(); p.paragraph_format.space_after=Pt(12)
r=p.add_run('Closing Certificate vs. Pre-Closing Covenants'); r.bold=True; r.font.size=Pt(15); r.font.color.rgb=RGBColor(31,78,121)

meta=doc.add_table(rows=4, cols=2); meta.alignment=WD_TABLE_ALIGNMENT.LEFT; meta.autofit=False
meta.columns[0].width=Inches(1.15); meta.columns[1].width=Inches(5.95)
rows=[('To','Veridian Health Systems, Inc. — Transaction Team'),('From','Pre-Closing Compliance Review'),('Date','April 25, 2025'),('Re','Lumenix Therapeutics, Inc. — Agreement and Plan of Merger dated January 15, 2025')]
for i,(a,b) in enumerate(rows):
    set_cell_text(meta.cell(i,0),a,bold=True,color='17365D',size=9); shade(meta.cell(i,0),'D9EAF7')
    set_cell_text(meta.cell(i,1),b,size=9)
    meta.cell(i,0).width=Inches(1.15); meta.cell(i,1).width=Inches(5.95)

doc.add_paragraph()
doc.add_heading('Executive Summary', level=1)
p=doc.add_paragraph()
p.add_run('Conclusion. ').bold=True
p.add_run('The April 25 draft Closing Certificate should not be accepted or relied on in its current form. The supporting records identify several apparent, and in several cases express, violations of Article VI that the certificate either denies or omits. Most significantly: (i) cash fell below the $25 million floor; (ii) the NOVA-LUPUS secondary endpoint was changed and an amendment submitted without documented prior written consent; (iii) new debt and capital expenditures exceeded the contractual caps; (iv) compensation, hiring and equity-award actions exceeded the permitted exceptions; (v) a tax election was made; and (vi) clinical-trial insurance had a six-day coverage gap. The certificate also asserts timely financial reporting despite two late deliveries.')
p=doc.add_paragraph()
p.add_run('Closing impact. ').bold=True
p.add_run('These matters implicate the Company’s performance condition in Section 7.2(b), the required certificate in Section 7.2(c), and potentially the no-MAE condition in Section 7.2(d) and representations condition in Section 7.2(a). Whether any individual breach is “material” for the Section 7.2(b) condition is fact-dependent; the clear historical covenant breaches do not disappear merely because later cured or because cash subsequently rose. Parent may waive conditions in its discretion, but any waiver should be explicit and in writing under Section 10.2. An inaccurate Closing Certificate creates particular exposure: Section 9.2(c) provides indemnification for certificate inaccuracies and Section 9.4(b) excludes those claims from the cap.')
p=doc.add_paragraph()
p.add_run('Recommended posture. ').bold=True
p.add_run('Treat this certificate as an unresolved draft. Obtain a complete, written event-and-consent record; correct the certificate and its schedules; evaluate the remaining conditions and any materiality/MAE implications; and deliver a properly dated, signed certificate as of April 30 only if it can be truthfully certified. Do not describe a post-event disclosure or cure as retroactive compliance with a covenant requiring prior consent or continuous performance.')

# Summary table
doc.add_heading('Highest-Priority Gaps', level=1)
t=doc.add_table(rows=1, cols=4); t.alignment=WD_TABLE_ALIGNMENT.CENTER; t.autofit=False
t.style='Table Grid'
widths=[1.25,1.35,2.5,2.0]
for c,w,txt in zip(t.rows[0].cells,widths,['Issue','Severity','Core evidence','Certificate treatment']):
    c.width=Inches(w); set_cell_text(c,txt,bold=True,color='FFFFFF',size=8.1); shade(c,'17365D')
set_repeat_table_header(t.rows[0])
summary=[
('Minimum cash','High / express breach','Mar. 31 cash: $24.38m vs. $25m floor','Claims continuous compliance'),
('NOVA-LUPUS protocol','High / express breach absent consent','Secondary endpoint changed; amendment filed Apr. 14','Claims no material deviation'),
('Debt / CapEx','High / apparent cap breaches','$625k debt; $3.275m CapEx incl. $1.475m clean-room project','Reports $450k / $1.8m only'),
('People / equity','High / apparent breach','$310k salary, $210k hire and 5,000 new options','Omitted; claims compliance'),
('Insurance','High / express gap','Policy expired Mar. 31; replacement effective Apr. 7','Claims uninterrupted coverage'),
('Tax election','High / likely breach if material','IRC §338(h)(10) election filed Apr. 14','Claims no material election'),
('Monthly reports','Moderate / technical breach','Feb. +5 days; Mar. +2 days','Claims Section 6.3(e) compliance'),
('Certificate form','Closing-condition defect','Unsigned, dated Apr. 25, not Closing Date','Not a compliant delivered certificate'),
]
for row in summary:
    cells=t.add_row().cells
    for j,(c,w,txt) in enumerate(zip(cells,widths,row)):
        c.width=Inches(w); set_cell_text(c,txt,bold=(j==0),size=7.8)
        if j==1: shade(c,'FCE4D6' if ('High' in txt) else 'FFF2CC')

# Scope

doc.add_heading('Scope and Analytical Framework', level=1)
doc.add_paragraph('This review compares the April 25, 2025 Closing Certificate with Article VI and Section 7.2 of the Agreement and the provided supporting records: the Interim Period Operational Events Summary, Schedule 6.2(g), the financial-statements delivery log, and the Apex CRO consent email chain. The Agreement’s own Clinical Development Plan (Exhibit C), Company representations, closing-certificate form (Exhibit B), and stated dates/thresholds are also used as reference points.')
doc.add_paragraph('The operational summary is expressly informational and disclaims being a representation or certification; it is nevertheless evidence that must be reconciled before officers make a closing certification. The Company Disclosure Letter, actual executed Apex and Voss agreements, bank transaction-level records, policy documents, tax election package, and any other consent/notice emails were not provided. Conclusions below are therefore classified as express, apparent, or potential and should be confirmed against those underlying records. This memo does not conclude that any identified event necessarily constitutes a Company Material Adverse Effect.')

# Detailed findings

doc.add_heading('Detailed Findings', level=1)
issue('1','Minimum cash covenant breached; notice and certification unsupported','HIGH — express breach on the supplied figures',
      'Section 6.3(g) requires at least $25,000,000 in Cash and Cash Equivalents at all times from the Agreement Date through Closing. Any shortfall, however brief, is expressly a breach, whether or not later cured. It also requires prompt written notice with a detailed explanation and restoration plan after any shortfall.',
      'The Operational Events Summary reports $24,380,000 at March 31, 2025—$620,000 below the floor—and $25,800,000 at April 25 after a $2,800,000 Solara milestone receipt on April 15. The Closing Certificate §4(m) and Exhibit B instead say the Company maintained the floor throughout and state only the start and April 25 balances.',
      'The March 31 balance contradicts the certificate’s uninterrupted-compliance statement and independently establishes a shortfall on the record as provided. The April 15 receipt cannot erase an “at all times” breach. No prompt breach notice, detailed explanation, or restoration plan is included in the materials. The certificate’s §4(n) blanket notice assurance is therefore unsupported and may be false. Confirm whether an earlier intramonth dip occurred and whether a compliant Section 6.3(g) notice was delivered.',
      'Obtain daily cash balances and bank confirmations from Jan. 15 through Closing, the date and content of any shortfall notice and restoration plan, and the source/use of the April 15 receipt. Correct the certificate to disclose the historical breach; seek an express written Parent waiver if desired. A later balance above $25m does not cure historical noncompliance.')

issue('2','NOVA-LUPUS endpoint change and protocol amendment without documented prior consent','HIGH — express consent requirement; no consent shown',
      'Section 6.3(f) prohibits protocol amendment without Parent’s prior written consent. It expressly deems any change to a secondary endpoint or statistical analysis plan a material deviation requiring that consent. Agreement Exhibit C §10 specifically identifies a change from ACR-50 to BICLA as a material amendment and requires prior written consent. Exhibit C §8 separately requires prompt notice of any DSMB protocol-modification recommendation.',
      'The Operational Events Summary says the DSMB recommended replacing the ACR-50 secondary endpoint with BICLA on Apr. 8; the CEO approved the recommendation Apr. 11; Protocol Amendment No. 3 (including an updated statistical analysis plan) was submitted to FDA Apr. 14; Veridian was notified Apr. 18. No prior written consent appears in the supplied record. Closing Certificate §4(l) says the trial proceeded without material deviation; §4(n) says notices were timely.',
      'This is a direct conflict with the agreement’s express example of a material deviation. Notification after approval and FDA submission is not prior consent. The 10-day interval from the DSMB recommendation to notice also raises a separate prompt-notice issue. The underlying science or FDA submission does not itself waive the contractual consent requirement.',
      'Obtain the full DSMB recommendation, protocol amendment, FDA acknowledgement, and any Parent consent/waiver. Determine whether any other protocol terms changed. Correct the certificate and disclose the event; evaluate a written waiver under Sections 7.2(b) and 10.2. Assess whether trial effects bear on Section 7.2(d), without assuming a deviation alone is an MAE.')

issue('3','Indebtedness exceeded the aggregate cap','HIGH — apparent express threshold breach',
      'Section 6.2(d) prohibits incurring Indebtedness over $500,000 in aggregate. The defined term specifically includes equipment financing obligations, regardless of structure.',
      'The certificate reports only a $450,000 March 15 draw on the Front Range revolver and says no other borrowed-money or capital-lease obligations were incurred. The Operational Events Summary reports an additional $175,000 equipment financing arrangement entered Apr. 10, bringing interim new Indebtedness to $625,000.',
      'On the stated facts, the equipment financing counts under the express definition and aggregate new debt exceeds the cap by $125,000. The certificate’s description omits a material category of indebtedness and is materially incomplete; the $450,000 draw alone does not establish compliance.',
      'Obtain the executed equipment-financing documents, funding date, balance and lien details, and any written Parent consent. Correct the indebtedness certification and disclose the $625,000 aggregate. Confirm any resulting default, payoff, or Closing Date debt treatment.')

issue('4','Capital expenditure cap exceeded; clean-room project omitted','HIGH — apparent individual and aggregate cap breaches',
      'Section 6.2(e) bars any Capital Expenditure above $1,250,000 individually or $3,000,000 in aggregate. “Capital Expenditure” includes acquisition or improvement of fixed assets and property/plant/equipment.',
      'The certificate reports $1,180,000 laboratory equipment plus $620,000 IT upgrades, totaling $1,800,000. The Operational Events Summary additionally reports a March 22 clean-room renovation/expansion construction contract valued at $1,475,000 and states total interim CapEx of $3,275,000.',
      'Including the clean-room project, the stated aggregate exceeds the cap by $275,000 and the individual project exceeds the individual cap by $225,000. The signed construction commitment appears to be a capital improvement; confirm the accounting/commitment treatment, but the Company’s own summary calls the amount CapEx and includes it in its total. The certificate’s figures and “no individual” statement omit the key project.',
      'Obtain the construction contract, change orders, invoices, capitalization analysis, and any Parent consent. Determine the amount committed/incurred during the Interim Period. Correct the certificate and quantify the overage; a later payment date should not be assumed to remove a committed project from the covenant.')

issue('5','Unpermitted compensation increase, senior hire, and option grant','HIGH — apparent breaches of Sections 6.2(g), (l) and (b)',
      'Section 6.2(g) prohibits base-pay increases over 5% and bonuses/retention/severance actions except those on Schedule 6.2(g) or with prior written consent. Section 6.2(l) requires prior written consent to hire an employee with annual base compensation above $200,000. Section 6.2(b) bars option grants, except for issuing shares upon exercise of options outstanding on the Agreement Date.',
      'The Operational Events Summary reports Dr. Helen Vargas’ base pay increased from $285,000 to $310,000 on Feb. 10 (about 8.8%); Derek Hollis was hired Apr. 2 at $210,000 and granted 5,000 options under a 2022 Equity Incentive Plan. No written Parent consent for these actions is included. The Closing Certificate §4(h) and §4(p) omit them; §4(c) describes only the permitted 12,000-share exercises.',
      'The Vargas increase is above the 5% threshold; Hollis exceeds the $200,000 hiring threshold; and a new option grant is not the permitted exercise-of-existing-options exception. Schedule 6.2(g) lists only three $40,000 bonuses and no salary adjustment, new hire, or options. These actions also make the certificate’s broad compliance statements unreliable.',
      'Obtain HR records, offer/option agreements, grant-approval records, and any written Parent consents. Identify whether the options were authorized or issued, their grant date, and the equity plan discrepancy noted below. Correct the certificate and seek express written waiver/consent as appropriate.')

issue('6','Schedule 6.2(g) retention-bonus terms do not match the actual arrangements','MODERATE — potential scope breach / inaccurate certification',
      'The Schedule permits $40,000 payments to each of Drs. Lin, Petrov and Ochoa on or after Mar. 1, subject to continued employment through payment, and states no additional conditions, performance milestones, or clawbacks apply. Section 6.2(g) permits only actions on the Schedule without consent.',
      'The certificate reports the same three recipients and $120,000 total, matching the Schedule’s amounts. The Operational Events Summary says each recipient signed an agreement conditioning payment on continued employment through the earlier of Closing or June 30 and imposing repayment if the recipient voluntarily departs before that date.',
      'The stated repayment obligation and extended retention condition conflict with the Schedule’s express “no additional conditions” and “no … clawback” language. At minimum, the certificate’s statement that all compensation actions were in accordance with the Schedule omits material terms. Whether the altered terms are a separate prohibited compensation arrangement depends on the executed agreements and whether Parent consented.',
      'Review the three signed bonus agreements and payment records; compare dates and conditions to the Schedule; identify any consent. Disclose the variance and correct §4(h). Do not characterize the bonuses as exactly Schedule-compliant without resolving the additional obligations.')

issue('7','Section 338(h)(10) tax election omitted from certificate','HIGH — likely prohibited if material; confirm materiality and consent',
      'Section 6.2(m)(i) bars making any material Tax Election without prior written consent. The defined term “Tax Election” expressly includes elections under Code §338(h)(10). Section 4.11(c) also addresses material elections since the 2023 Diagnostics disposition.',
      'The Operational Events Summary states that Lumenix filed a §338(h)(10) election on Apr. 14, 2025 relating to its 2023 disposition of Lumenix Diagnostics, LLC, for a tax-optimization purpose and expected tax-liability reduction. The certificate §4(j) states that no material Tax Election was made; no consent or disclosure-letter exception is provided in the packet.',
      'The filing is plainly a Tax Election; its materiality depends on the amount and significance of the tax consequences, which the summary does not quantify. The described purpose and tax effect make materiality a substantial concern. If material and not consented to, the filing breaches §6.2(m)(i) and contradicts the certificate; it may also affect the recertification of §4.11(c).',
      'Obtain the filed election, tax-advisor analysis, tax dollars at issue, and any prior written Parent consent or disclosure-letter exception. Determine materiality and whether the election is revocable. Correct the certificate and address the representation and covenant conditions expressly.')

issue('8','Clinical trial insurance had a six-day gap','HIGH — express no-gap covenant breach',
      'Section 6.2(j) requires existing or comparable replacement insurance to remain in force at all times, without any gap in coverage.',
      'The Operational Events Summary says Policy CTL-2024-8837 expired Mar. 31, 2025 and replacement CTL-2025-1204 became effective Apr. 7, leaving Apr. 1–6 uninsured. It says no claim or insurable event occurred during the gap. Certificate §4(o) and Exhibit C say coverage was maintained without lapse and the replacement policy was effective Apr. 7.',
      'The absence of a claim does not satisfy the continuous-coverage covenant. The source summary identifies an express gap and contradicts the certificate’s “without any lapse” statement. The certificate’s presentation of the replacement policy does not cure the six uncovered days.',
      'Obtain both full policies, binders, endorsements, premium and retroactive-coverage records, and any Parent consent. Confirm whether any retroactive continuity endorsement actually existed; absent evidence, treat the gap as a breach. Correct the certificate and evaluate exposure for uninsured-period claims.')

issue('9','Two monthly financial-statement deliveries were late','MODERATE — covenant breaches; closing materiality is fact-dependent',
      'Section 6.3(e) requires unaudited monthly balance sheet, income statement and cash flow statement within 20 calendar days after each month-end.',
      'The delivery log shows January delivered Feb. 18 (deadline Feb. 20), February delivered Mar. 25 (deadline Mar. 20; 5 days late), and March delivered Apr. 22 (deadline Apr. 20; 2 days late). The Closing Certificate Exhibit A item 13 says the statements were provided “in accordance with” §6.3(e); it does not disclose the late dates.',
      'The February and March reports were not delivered within the contractual deadline. The repeated, cumulative seven-day delay is a technical breach; whether it is material for Section 7.2(b) depends on operational impact, information requests, and the overall circumstances. It nevertheless makes the certificate’s affirmative §6.3(e) statement inaccurate as written.',
      'Correct the certificate; retain proof of contents and actual receipt. Confirm whether Parent granted a written extension/waiver or suffered prejudice, and include the lateness in the Section 7.2(b) materiality analysis. April statements were not yet due on Apr. 25 (the 20-day deadline after Apr. 30 is May 20).')

issue('10','Apex CRO consent is conditional and final approval is not documented','MODERATE — potential Section 6.2(f) breach / consent evidence gap',
      'Section 6.2(f) requires prior written Parent consent to enter into a Material Contract. Section 6.5 requires a written request at least 10 Business Days before the action and requires consent to be evidenced in a signed writing; an email from Parent’s General Counsel or CEO is sufficient. Silence is expressly not consent.',
      'Request sent Mar. 20 for a $2.3m, 24-month MSA; execution occurred Apr. 3. Parent GC David Stensrud replied Apr. 1: “no objection … provided pricing is market,” asked Lumenix to confirm final terms and send the executed agreement. Fossett’s Apr. 3 post-execution email says Apex rates are at or below market, but no subsequent Parent confirmation or executed MSA delivery appears in the provided chain.',
      'The request appears to provide more than 10 Business Days’ lead time, and the Parent GC’s email is in an acceptable form. But “no objection” conditioned on market pricing is not an unequivocal consent; the Company’s post-execution assertion of market pricing is not Parent’s written confirmation that the condition was satisfied. This creates a consent/documentation risk, not a conclusive finding that consent was absent. The Parent response also appears one Business Day later than the seven-Business-Day response period (Mar. 31 was day seven); late response does not create deemed consent.',
      'Obtain the complete request/attachments, fully executed MSA, objective pricing evidence, and any later Parent approval. Confirm whether the conditional email was intended and understood as consent and whether its condition was met before Apr. 3. Resolve in a signed waiver/ratification if needed; do not rely on silence.')

issue('11','Voss settlement: case number mismatch and possible non-monetary term issue','MODERATE — discrepancy; consent need depends on settlement terms',
      'Section 6.2(h) bars settlement above $250,000 individually or $500,000 aggregate, and separately bars any settlement involving injunctive or other non-monetary relief against the Company, regardless of amount. Agreement §4.9 identifies the disclosed Voss Litigation as Case No. 2024-CV-01892.',
      'The certificate describes a $235,000 settlement of *Voss v. Lumenix* as Case No. 2024-CV-03871 and says it included mutual non-disparagement, mutual covenant not to sue and a general release. The event summary describes the Voss dispute but does not provide a case number. No settlement agreement or Parent consent is supplied.',
      'The amount is below both monetary thresholds, but the certificate’s case number does not match the agreement’s disclosed Voss Litigation. Reconcile whether this is a typographical error, a second matter, or a different claim. Mutual covenants/releases are not necessarily “injunctive or other non-monetary relief against” the Company, but the actual settlement wording must be reviewed to determine whether §6.2(h)’s categorical restriction applies.',
      'Obtain the executed settlement, docket sheet and proof of payment; identify the correct case and confirm whether the disclosed litigation was fully resolved. Determine whether any term constitutes prohibited non-monetary relief and whether consent was obtained. Amend the certificate to accurately identify the matter and terms.')

issue('12','Required notices may have been delayed or incomplete','HIGH — material notice gaps possible',
      'Sections 6.3(d)(iii)–(iv) require prompt written notice of an actual or anticipated covenant breach and written Governmental Authority communications regarding product candidates. Section 6.3(g) separately requires prompt written notice of any cash-floor shortfall with cause and a restoration plan. Agreement Exhibit C §8 requires prompt notice of any DSMB recommendation for protocol modification.',
      'The Company received the LMX-2011 FDA CRL on Feb. 22 and informed Parent’s GC on Mar. 5 (11 calendar days later). It notified Parent of the Apr. 8 DSMB recommendation and protocol submission on Apr. 18 (after CEO approval Apr. 11 and FDA submission Apr. 14). The materials document a March 31 cash shortfall but include no separate contemporaneous notice/restoration plan. The certificate §4(n) says all required notices were timely.',
      '“Promptly” is not a fixed-day test, so the CRL timing is a potential rather than automatic breach. The later DSMB notice is especially concerning because the Agreement requires prompt DSMB notice and the event led to a consent-required amendment. The packet does not establish a timely cash-shortfall notice or its required detail. A later general diligence summary does not establish that the specific covenant notices were made promptly.',
      'Collect the actual notices, delivery evidence, any FDA correspondence, and Parent’s replies. Map each event to the notice trigger and timeline. Correct §4(n) if any notice was late or not delivered; explicitly disclose any notice breach and assess whether Section 6.3(d)(iii) was itself triggered by other covenant breaches.')

issue('13','Clinical plan metrics and asset descriptions do not reconcile','MODERATE — factual inconsistency; possible plan/representation issue',
      'Agreement Exhibit C sets NOVA-LUPUS target enrollment at approximately 420 and estimated primary readouts at Q3 2026 (interim) and Q1 2027 (final). Section 6.3(f) prohibits material deviations, including changes to sample size or statistical analysis. Agreement §4.7(b) describes LMX-2011 as a bispecific antibody.',
      'Closing Certificate §4(l) states 187 of 240 target patients enrolled and topline readout expected Q4 2026. The Operational Events Summary calls LMX-2011 a “novel small molecule,” while the Agreement calls it a bispecific antibody. The summary also describes LMX-5198 as a selective kinase inhibitor, consistent with its small-molecule description.',
      'The 240 versus approximately 420 enrollment target is a material unresolved discrepancy; if 240 reflects an actual target/sample-size change, prior written consent was required, while if it is a drafting error, the certificate is inaccurate. The Q4 2026 “topline” date may use a different milestone than the Agreement’s interim/final readouts, but should be reconciled. The LMX-2011 modality conflict undermines the accuracy of pipeline disclosures and the Article IV recertification; it is not possible to determine from this packet which description is correct.',
      'Confirm current protocol, enrollment target, amendment history, statistical plan, timeline definitions and consent. Confirm the correct LMX-2011 modality with regulatory/technical records and reconcile with Article IV/disclosure schedules. Correct the certificate and assess any changed facts under Sections 4.7, 6.3(f), 7.2(a) and 7.2(d).')

issue('14','Agreement and supporting record contain additional contract / equity-plan inconsistencies','MODERATE — verify before representation bring-down',
      'Article IV §4.8(b) lists a Master Services Agreement with Apex CRO among the Company’s existing Material Contracts. Sections 4.2(b) and 4.12(c) describe the Company’s 2019 Equity Incentive Plan and outstanding awards under that plan.',
      'The Closing Certificate and operational summary characterize the Apr. 3 Apex CRO MSA as a “new” contract, while the Agreement already refers to an Apex CRO MSA. The operational summary says Hollis’ new options were granted under a 2022 Equity Incentive Plan, not the 2019 plan described in the Agreement.',
      'There may be separate Apex agreements or a new statement of work under an existing MSA; the provided documents do not establish which. The 2022 plan reference may reflect an undisclosed second plan or an erroneous plan year. Either way, the current description should not be left unexplained in a certificate bringing down Article IV representations.',
      'Compare the signed April 3 agreement with the Material Contracts schedule, prior Apex MSA and any amendment/statement of work. Obtain the 2022 plan, board/grant approvals and capitalization ledger; reconcile the plan references and disclose any additional agreements or awards.')

issue('15','Interim conduct also raises an ordinary-course covenant question','MODERATE — fact-dependent, in addition to specific covenant issues',
      'Section 6.1(a) requires the Company to conduct business in the ordinary course consistent with past practice in all material respects; Section 6.1(b) requires commercially reasonable efforts to preserve its organization, workforce and key relationships.',
      'The operational record includes a $1.475m clean-room expansion, a new senior regulatory hire and option grant, an above-5% executive salary increase, a material tax election, and a protocol/endpoint change. The certificate §4(a) broadly states ordinary-course conduct and preservation of workforce/relationships.',
      'The specific restrictions in Section 6.2 and 6.3 govern many of these actions, but the number and scale of non-routine events also warrant a separate Section 6.1(a) analysis against past practice. The provided records do not establish that any individual event independently violates the ordinary-course standard, nor do they establish a failure of commercially reasonable preservation efforts under §6.1(b). The certificate’s unqualified statement is nevertheless not supportable without that analysis.',
      'Compare each event to past practice, budgets, approval processes and ordinary-course records; determine whether any event was taken at Parent’s express written request or covered by an exception. Correct §4(a) and disclose any independent Section 6.1 issue or written consent.')

# Certificate form section

doc.add_heading('Certificate and Closing-Condition Defects', level=1)
add_bullet('Unsigned and not dated as required. The supplied certificate has blank signature lines for both the CEO and CFO and is dated April 25, whereas Section 7.2(c) requires delivery of a certificate dated as of the Closing Date and signed by both officers. It is not, in its present form, a satisfied closing deliverable.')
add_bullet('Certification period stops early. Section 4 covers the “Interim Period” only through the certificate date (Apr. 25), although the required certificate is dated Apr. 30 and Section 7.2(b) tests performance through Closing. The final five days must be reviewed and the certificate refreshed as of Closing.')
add_bullet('Specific subsection coverage is incomplete. Section 7.2(c) expressly requires certifications with respect to each subsection of Sections 6.2 and 6.3. The certificate does not separately certify Section 6.3(c) (general legal/regulatory compliance and prompt notice of material noncompliance) or Section 6.3(h) (books and records maintained in ordinary course). Its broad Section 2 certification does not replace the express subsection-by-subsection requirement. The Exhibit B form itself ends with Section 6.3(g), but the operative text of Section 7.2(c) controls.')
add_bullet('Several specific certifications are affirmatively contradicted or incomplete: §§4(a), 4(c), 4(e), 4(f), 4(g), 4(h), 4(i), 4(j), 4(l), 4(m), 4(n), 4(o), 4(p), plus Exhibit A items 2, 3 and 13. The document should not be “fixed” by adding a general knowledge qualifier; the required certifications should accurately identify each matter and any written waiver.')
add_bullet('The certificate states it is delivered “in part” and that representations are made to the officers’ knowledge after due inquiry, while Section 7.2(c) requires certification that objective conditions have been satisfied. An added knowledge qualification should not dilute the negotiated condition or conceal known contrary facts.')
add_bullet('The certificate states the Closing is at the Company’s Boulder offices, while Agreement §2.3 specifies Whitfield & Crane’s Philadelphia offices or remote closing unless another place is mutually agreed. Confirm and document any agreed alternative; this is administrative, not an Article VI covenant issue.')
add_bullet('Section 5 says schedules were updated “in accordance with Section 6.6,” which is the access-to-information covenant, not a schedule-update mechanism. Correct this cross-reference and identify each written supplement or consent relied upon.')

# Other items / hierarchy

doc.add_heading('Items That Appear Consistent (Subject to Final Verification)', level=1)
add_bullet('The 12,000 shares issued Mar. 10 upon exercise of options outstanding on Jan. 15 fit the express Section 6.2(b) exception, assuming the options were actually outstanding on that date and exercised on their existing terms. This does not cover the separate 5,000-option grant to Hollis.')
add_bullet('The stated $235,000 Voss settlement is below the monetary limits in Section 6.2(h), subject to the non-monetary-relief analysis and correct case identification.')
add_bullet('HSR filings were made Feb. 3 and early termination was granted Mar. 12; the supplied record indicates Section 7.1(a) was satisfied, subject to confirming no other regulatory impediment.')
add_bullet('The three named retention-bonus amounts total $120,000, matching the Schedule. The discrepancy is in additional conditions/clawback terms, not the identities or headline amounts.')

# Action list

doc.add_heading('Recommended Pre-Closing Actions', level=1)
for text in [
'Hold approval of the current Closing Certificate. Obtain a signed, Closing-Date version only after the CEO and CFO have reviewed the complete record through April 30 and can make each required certification truthfully.',
'Prepare a single covenant exception schedule mapping every Section 6.2 and 6.3 subsection to (a) activity, (b) date, (c) amount, (d) consent/notice evidence, and (e) proposed correction/waiver. Specifically reconcile cash, debt, clean-room CapEx, people/options, tax election, insurance, DSMB protocol, late monthly statements and Voss settlement.',
'Obtain underlying primary records: daily cash/bank statements and cash notice; equipment finance and construction contract; bonus, offer and option agreements; tax election/advisor analysis; clinical insurance policies/binders; DSMB, protocol and FDA materials; Apex request/consent/final MSA and pricing support; Voss settlement and docket; and copies of all notices to Parent.',
'Reconcile the target-enrollment and timeline differences against the operative protocol and Exhibit C, and reconcile LMX-2011 modality, the prior Apex relationship and the equity-plan year against the disclosure schedules and underlying records.',
'Correct the certificate’s factual statements and add explicit certifications for Sections 6.3(c) and 6.3(h), as well as current status for every other subsection. Attach or identify supporting schedules without implying an unqualified clean record where exceptions exist.',
'For any breach or failed condition Parent elects to waive, use a specific written instrument authorized under Section 10.2, identify the underlying covenant and scope, and distinguish waiver of a closing condition from cure of a historical breach. Evaluate the Section 7.2(b) materiality and Section 7.2(d) MAE tests separately.',
'Assess potential Section 9.2(c) certificate-inaccuracy exposure and Section 9.4(b) uncapped treatment before finalizing language. Any certificate should be factually complete and not omit known events in a manner that could be characterized as intentional misrepresentation.'
]: add_bullet(text)

# Conclusion

doc.add_heading('Bottom Line', level=1)
p=doc.add_paragraph()
p.add_run('The record does not support the Closing Certificate’s current blanket statements that all covenants were performed, there was no material deviation, cash remained above the minimum at all times, insurance had no gap, and all required notices and financial statements were timely. ').bold=True
p.add_run('Several discrete covenant issues are supported by direct documentary contradictions, while other issues require the missing primary documents or a materiality determination. The immediate requirement is a corrected, signed certificate dated as of Closing, supported by full disclosure and written resolution of any conditions Parent chooses to waive—not reliance on the April 25 draft as written.')

p=doc.add_paragraph(style='Small Note')
p.add_run('Prepared from the materials identified above for transaction diligence. The conclusions are preliminary and subject to review of the complete Agreement and Disclosure Letter, executed contracts, consents, notices and underlying financial, clinical, insurance and tax records.')

# Avoid split rows where practical
for table in doc.tables:
    for row in table.rows:
        trPr=row._tr.get_or_add_trPr(); cant=OxmlElement('w:cantSplit'); trPr.append(cant)

# Set core properties
doc.core_properties.title='Compliance Gap Analysis Memo — Closing Certificate'
doc.core_properties.subject='Closing certificate review against merger agreement pre-closing covenants'
doc.core_properties.author='Pre-Closing Compliance Review'
doc.save(OUT)
print(OUT)
