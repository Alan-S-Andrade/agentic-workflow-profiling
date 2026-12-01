from docx import Document
from docx.shared import Inches, Pt, RGBColor
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.enum.table import WD_TABLE_ALIGNMENT, WD_CELL_VERTICAL_ALIGNMENT
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.enum.section import WD_SECTION, WD_ORIENT

out='/workspace/output/respondent-objections-to-document-requests.docx'
doc=Document()
sec=doc.sections[0]
sec.top_margin=Inches(.72); sec.bottom_margin=Inches(.72); sec.left_margin=Inches(.9); sec.right_margin=Inches(.9)
# default font
styles=doc.styles
for name in ['Normal','Body Text']:
    st=styles[name]; st.font.name='Times New Roman'; st._element.rPr.rFonts.set(qn('w:eastAsia'),'Times New Roman'); st.font.size=Pt(10.5)
    st.paragraph_format.space_after=Pt(5); st.paragraph_format.line_spacing=1.08
for name,size in [('Title',16),('Heading 1',13),('Heading 2',11)]:
    st=styles[name]; st.font.name='Times New Roman'; st._element.rPr.rFonts.set(qn('w:eastAsia'),'Times New Roman'); st.font.size=Pt(size); st.font.bold=True

# header/footer
header=sec.header.paragraphs[0]
header.alignment=WD_ALIGN_PARAGRAPH.CENTER
r=header.add_run('DRAFT — SUBJECT TO COMPLETION OF REASONABLE SEARCH AND CLIENT VERIFICATION')
r.bold=True; r.font.name='Times New Roman'; r.font.size=Pt(8); r.font.color.rgb=RGBColor(128,0,0)
footer=sec.footer.paragraphs[0]; footer.alignment=WD_ALIGN_PARAGRAPH.CENTER
run=footer.add_run('Respondent Aldersgate Capital Partners LLC — Responses to Claimant’s First Requests for Production  |  ')
run.font.name='Times New Roman'; run.font.size=Pt(8)
fld=OxmlElement('w:fldSimple'); fld.set(qn('w:instr'),'PAGE'); footer._p.append(fld)

# helper
def p(text='',bold=False,italic=False,align=None,style=None):
    para=doc.add_paragraph(style=style)
    if align is not None: para.alignment=align
    r=para.add_run(text); r.bold=bold; r.italic=italic
    r.font.name='Times New Roman'; r._element.rPr.rFonts.set(qn('w:eastAsia'),'Times New Roman')
    return para

def shade(cell, fill='D9E2F3'):
    tcPr=cell._tc.get_or_add_tcPr(); shd=OxmlElement('w:shd'); shd.set(qn('w:fill'),fill); tcPr.append(shd)

def set_cell(cell, text, bold=False, size=8.5):
    cell.text=''
    para=cell.paragraphs[0]; para.paragraph_format.space_after=Pt(1); para.paragraph_format.line_spacing=1.0
    r=para.add_run(text); r.bold=bold; r.font.name='Times New Roman'; r._element.rPr.rFonts.set(qn('w:eastAsia'),'Times New Roman'); r.font.size=Pt(size)
    cell.vertical_alignment=WD_CELL_VERTICAL_ALIGNMENT.TOP

def label_para(label,text):
    para=doc.add_paragraph(); para.paragraph_format.left_indent=Inches(.18); para.paragraph_format.first_line_indent=Inches(0); para.paragraph_format.space_after=Pt(5)
    rr=para.add_run(label+' '); rr.bold=True; rr.font.name='Times New Roman'; rr.font.size=Pt(10.5)
    rr2=para.add_run(text); rr2.font.name='Times New Roman'; rr2._element.rPr.rFonts.set(qn('w:eastAsia'),'Times New Roman'); rr2.font.size=Pt(10.5)
    return para

# caption
p('AMERICAN ARBITRATION ASSOCIATION',True,align=WD_ALIGN_PARAGRAPH.CENTER)
p('COMMERCIAL ARBITRATION',True,align=WD_ALIGN_PARAGRAPH.CENTER)
p('AAA Case No. 01-24-0003917',True,align=WD_ALIGN_PARAGRAPH.CENTER)
p('')
t=doc.add_table(rows=3, cols=1); t.alignment=WD_TABLE_ALIGNMENT.CENTER
for c,txt in zip([row.cells[0] for row in t.rows],['NADIA PETROV, Claimant,','v.','ALDERSGATE CAPITAL PARTNERS LLC, Respondent.']):
    set_cell(c,txt, bold=txt!='v.',size=10)
    c.paragraphs[0].alignment=WD_ALIGN_PARAGRAPH.CENTER
p('')
p("RESPONDENT ALDERSGATE CAPITAL PARTNERS LLC’S OBJECTIONS AND RESPONSES TO CLAIMANT’S FIRST SET OF REQUESTS FOR PRODUCTION OF DOCUMENTS",True,align=WD_ALIGN_PARAGRAPH.CENTER)
p('Served: April 21, 2025',align=WD_ALIGN_PARAGRAPH.CENTER)
p('DRAFT FOR COUNSEL REVIEW',True,align=WD_ALIGN_PARAGRAPH.CENTER)

p('PRELIMINARY STATEMENT',True,style='Heading 1')
p('Respondent Aldersgate Capital Partners LLC (“Aldersgate” or “Respondent”) serves these objections and responses to Claimant Nadia Petrov’s (“Claimant”) First Set of Requests for Production of Documents, served March 22, 2025. These responses are prepared for counsel’s review and remain subject to completion of a reasonable search, confirmation with the client, and supplementation as appropriate. Respondent has not represented that a production is complete merely by identifying documents it will produce.')
p('Respondent will produce nonprivileged responsive materials in its possession, custody, or control after a reasonable search, subject to the particularized limitations stated below. Where a request is overbroad but a narrower portion is relevant and proportional, Respondent states the narrower scope it will search and produce. The absence of a specific objection in one response does not waive an objection expressly stated elsewhere, but Respondent does not rely on general objections as a substitute for request-specific objections.')

p('GENERAL OBJECTIONS AND PRODUCTION PRINCIPLES',True,style='Heading 1')
items=[
('1. Proportionality and relevance. ','Procedural Order No. 1 limits discovery to information relevant and proportionate to the claims and defenses, calls for the narrowest reasonable scope, and disfavors broad, all-employee, multi-platform searches without a particularized basis. Respondent objects to requests to the extent they seek every document from 2012 to the present, all fund or investor information, every employee’s records, or every communication on every platform without limitation. The request-specific responses identify the relevant scope Respondent will search and produce.'),
('2. Privilege and work product. ','Respondent will withhold attorney-client communications and attorney work product. A draft privilege log identifying documents withheld in whole or in part is set out in Schedule A. The log is based on information presently available and will be supplemented if necessary. Nonprivileged, reasonably segregable factual material will be produced where practicable. Respondent does not waive protection by producing underlying nonprivileged facts or business records.'),
('3. Fund and third-party confidentiality. ','Some requested fund records contain limited-partner identities, individual commitments, capital accounts, distributions, side-letter terms, and portfolio-company confidential information. Procedural Order No. 1, Section IV.B, provides that bona fide third-party confidentiality obligations may be asserted before a confidentiality protocol is in place if the withholding party identifies the contractual provision and general nature of the information. The Fund III LPA §11.04(a), (b)(i), and (d), and materially similar Fund II provisions, require notice, reasonable efforts to obtain confidential treatment, and minimization for compelled disclosures; seven side letters contain enhanced protections. Respondent will not use confidentiality as a blanket objection to Petrov-specific or aggregate information. It will produce non-protected information and seek a suitable confidentiality arrangement and any contractually required notices before producing protected LP-specific information. Where feasible, Respondent will provide anonymized or aggregated information.'),
('4. Search scope and ESI. ','Consistent with Procedural Order No. 1, Respondent will conduct a reasonable search of the relevant records of Marcus Wren, Elise Tanaka, Graham Lister, and Rebecca Sato, retained Petrov files within Respondent’s possession, custody, or control, and relevant shared or centralized repositories. For communications, the presently appropriate sources are corporate email and Aldersgate’s business Slack records, together with other identified repositories reasonably likely to hold unique responsive information. Respondent objects to an obligation to search every employee, every personal account/device, every messaging platform, or every conceivable repository absent a particularized showing that relevant, nonduplicative information is likely there. Any source-specific expansion will be addressed through meet-and-confer or application to the Arbitrator.'),
('5. Format. ','Production will be in a reasonably usable format consistent with Procedural Order No. 1. Spreadsheets and models for which formulas or linked cells are material will be produced in native format where reasonably available. Other ESI may be produced as searchable PDF or another reasonably usable format with the metadata fields required by the Order, to the extent reasonably available. Respondent objects to the extent Claimant’s instruction demands native format and preservation of all metadata for every document regardless of proportionality or usability.'),
('6. Continuing response and preservation. ','Respondent will preserve materials reasonably understood to be responsive and will supplement these responses if required by the applicable rules and Procedural Order No. 1. Respondent objects to any instruction that expands its obligations beyond those established by the Order or applicable rules.')]
for a,b in items: label_para(a,b)
p('REQUEST-SPECIFIC OBJECTIONS AND RESPONSES',True,style='Heading 1')

responses=[
('1','Employment and personnel records',
 'Respondent objects to the extent this request seeks documents from 2012 onward, records of persons other than Petrov, or every document merely “relating to” her employment. Those materials are not reasonably tailored to the employment period or claims at issue.',
 'Respondent will produce Petrov’s Employment Agreement and any amendments, offer and onboarding records, records reflecting her title, duties, reporting relationships, and material changes, and organizational charts that show her role, for March 3, 2017 through January 12, 2024, to the extent located after a reasonable search. Personal information unrelated to the claims may be redacted.'),
('2','Compensation',
 'Respondent objects to peer compensation records and comparisons to the extent they identify nonparty employees or seek their individual compensation without a particularized need. It further objects to all tax and compensation records beyond those relevant to Petrov’s own compensation and the challenged bonus determination.',
 'Respondent will produce Petrov’s base salary history, her bonus determinations and payment records, her W-2 or equivalent compensation tax records, and nonprivileged materials reflecting the process and communications concerning her bonus for 2017–2024. Respondent will produce any Petrov-specific target bonus documentation located. If a comparison to peers exists and is relevant to her determination, Respondent will produce it in redacted or anonymized form where practicable.'),
('3','Performance reviews and promotion',
 'Respondent objects to underlying survey responses or feedback identifying nonparty employees, and to materials concerning employees other than Petrov. The requested period is limited to Petrov’s employment.',
 'Respondent will produce Petrov’s performance reviews, evaluations, written feedback, warnings or improvement plans, if any, and nonprivileged documents concerning her promotion to Managing Director effective January 1, 2020, including relevant recommendations and minutes. Identifying details of nonparty reviewers may be redacted where not material.'),
('4','CIPA and carried-interest grants',
 'Respondent objects to drafts or communications that disclose attorney advice or work product, and to materials about other participants’ allocations except insofar as necessary to understand Petrov’s own contractual interest. The broad request for all negotiation materials is otherwise limited to the actual agreements and material nonprivileged negotiations.',
 'Respondent will produce the executed April 1, 2017 CIPA, the August 15, 2020 First Amendment, any other executed amendment or restatement located, schedules or exhibits, Petrov-specific allocation and vesting records, and nonprivileged documents concerning negotiation or administration of her grant. The agreements state Petrov’s Fund II and Fund III allocations and vesting schedules; Respondent does not concede Claimant’s characterizations of their effect.'),
('5','Good Leaver/Bad Leaver determination',
 'Respondent objects to materials analyzing leaver provisions for persons other than Petrov as overbroad and not proportional absent a narrower comparator showing. It objects to legal analyses, counsel communications, and opinion work product as privileged and protected.',
 'Respondent will produce nonprivileged records reflecting the Bad Leaver classification, the factual grounds and decision process, and the application of the relevant contractual provisions to Petrov, including any final written determination, if one exists, and nonprivileged factual materials. Legal advice and counsel’s analysis will be withheld and identified in Schedule A to the extent responsive.'),
('6','Petrov compliance investigation',
 'Respondent objects to the extent the request seeks privileged communications with counsel, counsel-directed legal analysis, or unrelated third-party personal information. It also objects to any request for materials outside the November 6–December 20, 2023 investigation and the resulting termination decision, except later documents directly addressing that investigation.',
 'Respondent will produce nonprivileged materials concerning the investigation, including its factual findings, evidence reviewed, nonprivileged investigative notes and interview records, the final factual report or summary, relevant communications among the identified decision-makers, and nonprivileged documents reflecting use of the findings in the termination decision. Respondent will withhold counsel communications and protected work product as logged. Third-party personal information unrelated to the issues may be redacted.'),
('7','Compliance Policy',
 'Respondent objects to the extent this request seeks versions not in effect during Petrov’s employment or materials with no bearing on notice, application, or enforcement of the policy. The request is otherwise appropriately limited to the relevant policy and Petrov’s acknowledgment.',
 'Respondent will produce the June 1, 2019 and March 15, 2022 versions of the Information Security and Electronic Communications Policy, any relevant redline or revision history, adoption/approval and employee distribution materials, training or acknowledgment records applicable to Petrov, and any signed acknowledgment located after reasonable search.'),
('8','Fourteen personal-email communications',
 'Respondent objects to the extent the request demands forensic collection or recovery of all metadata from personal accounts/devices beyond materials in Respondent’s possession, custody, or control, or seeks unrelated personal information in attachments. Respondent will not represent that it controls the original Gmail account.',
 'Respondent will produce copies of the fourteen emails and responsive attachments identified or collected in the compliance investigation that are in Respondent’s possession, custody, or control, together with available associated metadata and nonprivileged records showing how the communications were identified or obtained. Responsive investigative analyses will be produced subject to the privilege and work-product objections above.'),
('9','Other employees’ personal-channel compliance matters',
 'Respondent objects that the request seeks every review, inquiry, and disciplinary proceeding involving any employee and any personal device or messaging platform over more than five years, without regard to similarity, materiality, or role. That scope is disproportionate and implicates nonparty privacy.',
 'Respondent will search for materially comparable instances from June 1, 2019 through January 12, 2024 involving senior investment professionals’ use of personal email or messaging channels for business information, and will produce nonprivileged records of any such matters and outcomes in anonymized or redacted form where practicable. Respondent will not produce unrelated employee personnel files or investigations involving different conduct.'),
('10','Fund II performance data',
 'Respondent objects to production of all quarterly performance models, workpapers, PME analyses, and LP-specific records from inception to present as overbroad and disproportionate. Most such material does not bear on Petrov’s entitlement or the calculation of the carry pool. LP-specific information is also subject to third-party confidentiality protections described above.',
 'Respondent will produce fund-level summaries and nonprivileged waterfall, carry, and distribution materials reasonably necessary to test the Fund II carry pool and Petrov’s claimed share, including relevant Hargrove reconciliations and available aggregate performance data. Respondent will not produce unrelated investment-level workpapers or individual LP data absent further agreement or order.'),
('11','Fund III performance data',
 'Respondent objects to all fund-wide models, valuations for every portfolio company, and underlying workpapers from inception to present as broader than the dispute. The relevant information concerns Fund III’s aggregate performance, MedNova’s value, and projected carry. LP-specific records are subject to third-party confidentiality obligations.',
 'Respondent will produce nonprivileged Fund III aggregate performance information and waterfall/projection materials reasonably necessary to evaluate Petrov’s claimed share and the effect of MedNova’s valuation, including relevant aggregate NAV and carry information. MedNova valuation records are addressed in Requests 15–18. Respondent will not produce underlying models for unrelated portfolio companies or individual LP information absent further agreement or order.'),
('12','LP reports and investor letters',
 'Respondent objects to every report draft and every attachment from inception to present to the extent not materially different from final versions or relevant to Petrov’s claims. The request also encompasses LP-specific confidential information and extensive material unrelated to Petrov.',
 'Respondent will produce final Fund II and Fund III reports, annual reports, and investor letters reasonably relevant to the claimed carry, fund performance, MedNova valuation, and Fund IV track-record theory, including relevant reporting from the period of Petrov’s employment and subsequent reports that materially bear on the disputed valuation or carry calculation. Nonmaterial drafts will not be produced; materially different, nonprivileged drafts will be produced if located. LP-specific information will be redacted or handled subject to appropriate protections.'),
('13','LP capital account statements',
 'Respondent objects to individual LP capital account statements, names, commitments, and distribution histories as irrelevant to Petrov’s individual carry claim and protected by the LPA and side letters. The request for all statements since inception is disproportionate.',
 'Respondent will produce aggregate or anonymized materials, if any, reasonably necessary to understand fund-level capital, distributions, and the carried-interest waterfall, together with Petrov-specific carry account statements. Respondent will not produce statements identifying individual LP accounts absent consent, an agreed protective protocol, or an order.'),
('14','Investor communications',
 'Respondent objects to all communications with each investor concerning every fund topic since inception. This request lacks meaningful subject and time limits and seeks substantial nonparty confidential information. It is also duplicative of Requests 12, 16–18, and 26–28.',
 'Respondent will produce nonprivileged investor communications and materials that specifically address MedNova’s valuation, Fund III performance/track record, the relevant valuation concerns, or Petrov, and that bear on the claims or defenses. Other routine capital call, distribution, portfolio, and LP-specific communications will not be produced unless they contain such relevant information. Identifying LP information will be redacted or protected as appropriate.'),
('15','MedNova valuation',
 'Respondent objects to the extent this request seeks every item concerning MedNova through the present, including duplicative drafts, ordinary-course materials with no valuation or claim relevance, or unrelated information about other investments. It will be limited to materials bearing on valuation, Petrov’s October 18, 2023 memorandum, the investigation/termination, or the claimed Fund IV use.',
 'Respondent will produce nonprivileged internal valuation models and analyses concerning MedNova from its September 2022 acquisition through the present to the extent they bear on valuation, including relevant Q3 2023 and subsequent valuations, valuation inputs and assumptions, and materials reflecting review or reconsideration after Petrov’s memorandum. The production will include relevant deal-team and portfolio-monitoring materials; unrelated portfolio-company information may be redacted.'),
('16','Northbridge valuation materials',
 'Respondent objects to privileged communications with counsel and protected work product, and to any demand for nonparty Northbridge materials outside Respondent’s possession, custody, or control. Respondent objects to duplicative drafts that do not differ materially.',
 'Respondent will produce the September 30, 2023 Northbridge fairness opinion, relevant engagement documents, final and materially different draft valuation reports in Respondent’s possession, nonprivileged communications and data/assumptions provided to Northbridge, and nonprivileged materials concerning methodology or valuation discussions. Counsel communications and protected work product will be withheld and logged. Any nonparty materials outside Respondent’s control are not within this response.'),
('17','MedNova board, investment committee, and internal materials',
 'Respondent objects to materials relating to other portfolio companies or MedNova topics unrelated to valuation, Petrov’s role, or the claims, and to unbounded production of every board or committee record through the present.',
 'Respondent will produce nonprivileged investment committee, portfolio review, and internal materials concerning MedNova’s valuation, clinical/regulatory developments, financial prospects, and relevant investment monitoring from September 2022 to the present, including materials bearing on Petrov’s valuation concerns. Information about other portfolio companies or unrelated confidential matters may be redacted.'),
('18','Response to Petrov’s October 18, 2023 memorandum',
 'Respondent objects only to the extent the request seeks privileged legal advice or work product, or duplicative materials already produced. The request is otherwise focused on a central issue in the arbitration.',
 'Respondent will produce nonprivileged documents and communications reflecting receipt, review, discussion, analysis, or disposition of Petrov’s memorandum, including records concerning any decision to maintain, revise, or reaffirm MedNova’s valuation. Counsel advice and protected work product will be withheld and logged.'),
('19','Fund II waterfall and carry allocation',
 'Respondent objects to all waterfall files and supporting records from inception to present insofar as they include individual participant allocations unrelated to Petrov, investor-level data, or duplicative calculations. It will not withhold fund-level calculations needed to evaluate Petrov’s claimed share merely because they are confidential.',
 'Respondent will produce nonprivileged Fund II waterfall calculations, aggregate carry pool/distribution records, relevant Hargrove reconciliations, and calculations reflecting Petrov’s own allocation and distributions, sufficient to show the relevant preferred return, catch-up, and split calculations. Other participants’ individual allocations and LP-level data will be redacted or withheld subject to appropriate protections.'),
('20','Fund III waterfall and projections',
 'Respondent objects to all scenarios and models from inception to present, including unrelated portfolio and participant data, except projections reasonably related to Petrov’s claim. Fund III carry is contingent and projected amounts are not admissions of value or entitlement.',
 'Respondent will produce nonprivileged Fund III waterfall and projected-carry calculations reasonably related to Petrov’s 3.75% allocation, including available base/upside/downside or sensitivity analyses addressing MedNova’s valuation. Other participant allocations and unrelated assumptions may be redacted. Respondent does not admit the stated projected carry amount or that a projection establishes damages.'),
('21','Carry distributions and Hargrove communications',
 'Respondent objects to all notices, bank records, and communications concerning every participant and every distribution where the information does not concern Petrov or the aggregate carry calculation. Bank and payment information of others is private and not needed to adjudicate Petrov’s entitlement.',
 'Respondent will produce nonprivileged distribution calculations, approval records, relevant Hargrove communications, and payment/accounting records concerning Petrov and aggregate Fund II/Fund III carry distributions necessary to determine her claimed entitlement. Personal banking information and other participants’ identifiable payment details will be redacted.'),
('22','Carry allocations among all employees and partners',
 'Respondent objects to individual allocation percentages, names, rationales, and forfeiture/settlement details for all participants as irrelevant and disproportionate, and as commercially and personally confidential. A broad request for all allocation events is not narrowly tied to Petrov.',
 'Respondent will produce records of Petrov’s own Fund II and Fund III allocations, changes to them, and the total fund carry pool or aggregate information necessary to calculate her share. It will not produce a roster of other participants or their individual allocations, rationale, or departure outcomes except to the limited anonymized extent described in Responses 29–30.'),
('23','Communications referencing Petrov, October 2023–January 2024',
 'Respondent objects to a search of all employees and all applications/devices for every communication “relating to” Petrov, without custodian, subject, or source limits. The request also seeks privileged communications and overlaps Requests 24–25.',
 'Respondent will search the corporate email and business Slack records of Wren, Tanaka, Lister, and Sato, relevant shared repositories, and retained Petrov files for nonprivileged communications specifically concerning Petrov, her valuation memorandum, compliance investigation, termination, compensation, or carry from October 1, 2023 through January 31, 2024. Responsive materials will be produced; privileged materials will be logged. No search of every employee’s personal platform/device is agreed absent particularized need.'),
('24','Wren/Tanaka communications with counsel, consultants, and advisors',
 'Respondent objects to attorney-client communications and work product, including counsel-directed consultant materials prepared in anticipation of claims. It further objects to all communications with any advisor that merely mention Petrov but have no bearing on the claims, and to searches of every platform/device.',
 'Respondent will search the identified custodians’ reasonably accessible business records for nonprivileged communications with consultants or advisors concerning Petrov’s valuation memorandum, investigation, termination, or carry during October 1, 2023 through January 31, 2024. Attorney communications and protected counsel-directed materials will be withheld and logged. Nonprivileged, responsive business communications will be produced.'),
('25','Employee communications about termination, investigation, or carry',
 'Respondent objects to a firmwide search across all employees and all media for the full four-month period without limitations, and to privileged communications. The request is duplicative of Requests 6, 23, and 24.',
 'Respondent will produce nonprivileged communications within the reasonable search described in Response 23 that specifically concern Petrov’s investigation, termination, or carried-interest treatment during October 1, 2023 through January 31, 2024. Privileged materials will be logged; duplicative items need be produced only once.'),
('26','Fund IV fundraising and formation',
 'Respondent objects to the extent this request assumes the existence of a particular successor fund or seeks every formation, marketing, investor, pipeline, and placement-agent document without a connection to Petrov’s retaliation theory. The request is overbroad as to subject matter and time.',
 'Without admitting any characterization of a successor fund, Respondent will produce nonprivileged materials from January 1, 2023 to January 31, 2024 that use or discuss Fund II/Fund III performance or MedNova valuation in connection with a contemplated successor-fund marketing or fundraising effort, insofar as they bear on the allegations. Other fundraising materials, prospect identities, commitments, fee terms, and unrelated pipeline information will not be produced absent a particularized showing and appropriate protections.'),
('27','Use of track record and MedNova in Fund IV materials',
 'Respondent objects to materials that do not refer to Fund II/Fund III performance or MedNova, and to investor-identifying or commercially sensitive information beyond the relevant presentations and statements. It objects to requests for duplicative versions that do not differ materially.',
 'Respondent will produce nonprivileged Fund IV-related marketing, fundraising, and investor materials that reference Fund II or Fund III track record or MedNova’s valuation, clinical results, or progress, including materially different drafts if located. Confidential investor-specific details may be redacted or handled under an agreed or ordered protection.'),
('28','Fund IV investor and advisor communications',
 'Respondent objects to all fundraising communications with every existing or prospective investor, placement agent, consultant, or advisor, and to broad production of third-party confidential or LP-identifying information. The request is not limited to the subject matter relevant to the claims.',
 'Respondent will produce nonprivileged communications from January 1, 2023 to January 31, 2024 that specifically discuss Fund II/Fund III performance, MedNova valuation or progress, or Petrov in the context of a contemplated successor-fund raise. Routine fundraising, investor-specific commitment negotiations, and unrelated due diligence communications are outside the narrowed response. LP-identifying and side-letter-protected information will be redacted or addressed after required notice/protective steps.'),
('29','Departures of other Aldersgate employees',
 'Respondent objects to every termination, resignation, exit interview, separation agreement, and discussion for all employees over 2022–2024 as disproportionate, private, and not reasonably limited to relevant comparators. Departures of employees with materially different roles or circumstances do not bear on Petrov’s treatment.',
 'Respondent will identify and search for departures from January 1, 2022 through December 31, 2024 of senior investment professionals whose conduct or circumstances are materially comparable to the issues raised here. Respondent will produce nonprivileged records sufficient to show the relevant departure circumstances and classification, using anonymized or redacted form where practicable. It will not produce unrelated personnel files or complete separation agreements absent further agreement or order.'),
('30','Comparative carry treatment of departed employees',
 'Respondent objects to individual CPAs, allocations, settlement amounts, and named employee records for every departing employee. Such information is sensitive and overbroad beyond comparable senior investment professionals and materially similar circumstances.',
 'Respondent will produce nonprivileged, anonymized records or summaries, to the extent maintained, sufficient to show Good Leaver/Bad Leaver treatment, vesting status, and whether carry was retained, forfeited, paid, or settled for materially comparable departing senior investment professionals during 2022–2024. Individual names, precise unrelated compensation, and non-comparable cases will be redacted or excluded, subject to further meet-and-confer.'),
('31','Forensic imaging of personal devices',
 'Respondent objects to wholesale forensic imaging of Wren’s and Tanaka’s personal devices, including deleted and personal data, as extraordinarily intrusive, overbroad, and inconsistent with Procedural Order No. 1 §IV.C. Claimant has not made the required particularized showing that relevant evidence likely exists only on those devices, is unavailable from less intrusive sources, that destruction or concealment is credibly likely, or that imaging can be narrowly limited. The requested 14-day imaging deadline is also inconsistent with the Order’s application procedure.',
 'Respondent will search reasonably accessible corporate email, business Slack, and relevant shared repositories for responsive business communications. Respondent will not produce complete forensic images or permit wholesale imaging. If a particular relevant business communication is shown likely to exist only on a personal device and unavailable through less intrusive means, Respondent will meet and confer regarding a targeted collection, subject to a protocol protecting personal and irrelevant data and any application required by the Order.'),
('32','Retention policies, litigation holds, preservation, and destruction',
 'Respondent objects to all retention/destruction records and a log of every document destroyed by any Aldersgate employee since January 1, 2024, regardless of relevance, which is disproportionate. It further objects to counsel communications, counsel’s preservation strategy, and Thornfield materials protected as attorney work product. The existence of a consulting engagement does not make every related record privileged; nonprivileged terms will be produced as stated below.',
 'Respondent will produce nonprivileged retention and preservation policies in effect during the relevant period, litigation-hold notices and implementation communications concerning Petrov or this arbitration, and nonprivileged matter-specific records reflecting relevant destruction or deletion, if any, located after reasonable search. Respondent will produce nonprivileged commercial terms of the Thornfield engagement letter, with any portion reflecting counsel’s litigation strategy redacted if necessary. Thornfield’s counsel-directed report and counsel’s custodian/inventory work product will be withheld and logged. Respondent will not create a log of all unrelated routine deletions across the firm.')
]

for num,title,ob,resp in responses:
    hp=doc.add_paragraph(style='Heading 2'); hp.paragraph_format.keep_with_next=True
    rr=hp.add_run(f'REQUEST NO. {num}: {title}'); rr.bold=True; rr.font.name='Times New Roman'; rr.font.size=Pt(11)
    label_para('OBJECTION:',ob)
    label_para('RESPONSE:',resp)

land=doc.add_section(WD_SECTION.NEW_PAGE)
land.orientation=WD_ORIENT.LANDSCAPE
land.page_width=Inches(11); land.page_height=Inches(8.5)
land.top_margin=Inches(.5); land.bottom_margin=Inches(.5); land.left_margin=Inches(.5); land.right_margin=Inches(.5)
land.header.is_linked_to_previous=True; land.footer.is_linked_to_previous=True
p('SCHEDULE A — PRIVILEGE LOG',True,style='Heading 1')
p('The entries below identify documents withheld in whole or part on privilege or work-product grounds, based on information presently available. Recipient lists reflect available records; no BCC recipient is identified in the present log information. Where nonprivileged factual material is reasonably segregable, Respondent will produce that material. The log will be supplemented if the completed review identifies additional responsive withheld documents.',italic=True)

logs=[
('PRIV-001','Nov. 8, 2023','Marcus Wren','Thomas Morrow','Email','Client communication seeking legal advice concerning Petrov employment matter and potential carried-interest obligations.','Attorney-client privilege','23–25','Advice sought from outside counsel; confidential client communication.'),
('PRIV-002','Nov. 9, 2023','Thomas Morrow','Marcus Wren','Legal memorandum (4 pp.)','Outside counsel’s analysis of enforceability of the Bad Leaver provision and potential legal exposure concerning employment and compensation.','Attorney-client privilege; work product','19–25','Confidential legal advice and counsel’s legal analysis prepared in anticipation of dispute.'),
('PRIV-003','Nov. 15, 2023','Rebecca Sato','Thomas Morrow','Email','In-house counsel transmits factual background to outside counsel to obtain legal advice concerning the compliance investigation and termination.','Attorney-client privilege','6–9, 23–25','Confidential communication between counsel for the purpose of obtaining legal advice.'),
('PRIV-004','Nov. 20, 2023','Thomas Morrow','Rebecca Sato','Email','Outside counsel’s legal guidance to in-house counsel concerning the scope and conduct of the investigation and related documentation.','Attorney-client privilege; work product','6–9','Confidential legal advice and investigation guidance prepared in anticipation of a dispute.'),
('PRIV-005','Dec. 2, 2023','Rebecca Sato','Marcus Wren; Elise Tanaka','Memorandum','In-house counsel’s legal assessment of investigation findings and termination options, including legal recommendations.','Attorney-client privilege; work product','1–9, 23–25','Confidential legal advice to company decision-makers; reflects counsel’s mental impressions.'),
('PRIV-006','Dec. 3, 2023','Rebecca Sato','Graham Lister','Email forwarding PRIV-005','Forwarding of counsel memorandum to the Chief Compliance Officer for factual review of investigative findings.','Attorney-client privilege; work product (asserted)','6–9, 23–25','Limited transmission to the CCO who conducted the investigation for factual verification needed for counsel’s legal advice; no waiver intended. Any segregable nonprivileged factual material will be produced.'),
('PRIV-007','Dec. 5, 2023','Graham Lister','Rebecca Sato','Email','CCO’s factual corrections and confirmations in response to counsel’s request concerning investigation findings.','Attorney-client privilege (asserted); work product','6–9, 23–25','Confidential factual input provided to in-house counsel to enable legal advice; any reasonably segregable nonprivileged facts will be produced.'),
('PRIV-008','Dec. 10, 2023','Rebecca Sato','Thomas Morrow','Email with attachment','In-house counsel transmits revised legal assessment incorporating factual corrections and requests further legal advice concerning termination process and timing.','Attorney-client privilege; work product','6–9, 23–25','Confidential attorney communication seeking and providing legal advice; reflects litigation preparation.'),
('PRIV-009','Dec. 15, 2023','Thomas Morrow','Marcus Wren; Rebecca Sato','Email','Outside counsel’s advice regarding procedures, documentation, and timing for a potential termination for Cause.','Attorney-client privilege; work product','1–9, 23–25','Confidential legal advice and counsel’s analysis prepared in anticipation of dispute.'),
('PRIV-010','Jan. 3, 2024','Rebecca Sato / Aldersgate','Thornfield Consulting Group','Executed engagement letter','Engagement of Thornfield for counsel-directed litigation readiness and document-preservation review. Nonprivileged commercial terms will be produced; only any segregable portion revealing counsel’s litigation strategy is withheld/redacted.','Work product (limited redaction)','6–9, 23–25, 32','The limited redaction reflects counsel’s direction and anticipated-claims strategy; ordinary commercial terms are not withheld.'),
('PRIV-011','Jan. 15, 2024','Thornfield Consulting Group','Rebecca Sato; Thomas Morrow','Report/memorandum','Consultant’s preservation findings and recommendations prepared at counsel’s direction in anticipation of claims.','Work product','6–9, 32','Consultant report reflects counsel-directed litigation preparation, analysis, and recommendations.'),
('PRIV-012','Jan. 20, 2024','Thornfield Consulting Group','Ava Chen','Email with document-inventory attachment','Consultant’s custodian and document inventory transmitted to counsel to implement preservation measures.','Work product','32','Counsel-directed inventory reflects selection of custodians and categories and litigation strategy.'),
('PRIV-013','Jan. 5, 2024','Rebecca Sato','Marcus Wren; Elise Tanaka','Email','In-house counsel’s legal advice concerning timing and documentation of the termination decision and legal risk.','Attorney-client privilege','1–5, 23–25','Confidential legal advice to company decision-makers.'),
('PRIV-014','Jan. 7, 2024','Thomas Morrow','Marcus Wren; Elise Tanaka; Rebecca Sato','Email','Outside counsel’s legal advice and recommended parameters for the termination meeting and related documentation.','Attorney-client privilege; work product','1–5, 23–25','Confidential legal advice and counsel’s litigation preparation.'),
('PRIV-015','Jan. 10, 2024','Thomas Morrow','Rebecca Sato','Draft document with redline','Outside counsel’s annotated draft of the termination letter containing legal revisions and comments.','Attorney-client privilege; work product','1–5','Counsel’s confidential draft and annotations reflect legal advice and mental impressions; final termination letter is not withheld.'),
('PRIV-016','Jan. 25, 2024','Rebecca Sato','Thomas Morrow','Email','In-house counsel’s communication concerning post-termination developments, potential claims, and communications from Petrov’s personal counsel.','Attorney-client privilege; work product','23–25','Confidential legal communication concerning anticipated dispute and litigation strategy.'),
('PRIV-017','Feb. 1, 2024','Thomas Morrow','Marcus Wren; Elise Tanaka; Rebecca Sato','Legal memorandum','Outside counsel’s assessment of potential claims, damages exposure, and litigation strategy concerning Petrov.','Attorney-client privilege; work product','19–25','Confidential legal analysis and opinion work product prepared in anticipation of arbitration.'),
('PRIV-018','Nov. 22, 2023','Rebecca Sato','Marcus Wren; Elise Tanaka','Email','In-house counsel’s legal analysis of the Cause definition as applied to the ongoing investigation.','Attorney-client privilege','6–9, 23–25','Confidential legal advice to company decision-makers.')]

# schedule table landscape-ish compact 9 columns
cols=['Entry','Date','Author / Sender','Recipients','Type','Nonprivileged description','Privilege asserted','Request Nos.','Basis']
tab=doc.add_table(rows=1,cols=len(cols)); tab.alignment=WD_TABLE_ALIGNMENT.CENTER; tab.autofit=False
widths=[.55,.68,1.0,1.0,.78,2.15,1.08,.65,1.35]
for i,(c,w) in enumerate(zip(tab.rows[0].cells,widths)):
    c.width=Inches(w); set_cell(c,cols[i],True,7.5); shade(c,'B4C7E7')
# repeat header
trPr=tab.rows[0]._tr.get_or_add_trPr(); rep=OxmlElement('w:tblHeader'); rep.set(qn('w:val'),'true'); trPr.append(rep)
for entry in logs:
    cells=tab.add_row().cells
    for i,(c,w,txt) in enumerate(zip(cells,widths,entry)):
        c.width=Inches(w); set_cell(c,txt,size=7.4)
# table borders
for row in tab.rows:
    for c in row.cells:
        tcPr=c._tc.get_or_add_tcPr()
        mar=OxmlElement('w:tcMar')
        for side,val in [('top','50'),('start','55'),('bottom','50'),('end','55')]:
            el=OxmlElement('w:'+side); el.set(qn('w:w'),val); el.set(qn('w:type'),'dxa'); mar.append(el)
        tcPr.append(mar)

portrait=doc.add_section(WD_SECTION.NEW_PAGE)
portrait.orientation=WD_ORIENT.PORTRAIT
portrait.page_width=Inches(8.5); portrait.page_height=Inches(11)
portrait.top_margin=Inches(.72); portrait.bottom_margin=Inches(.72); portrait.left_margin=Inches(.9); portrait.right_margin=Inches(.9)
portrait.header.is_linked_to_previous=True; portrait.footer.is_linked_to_previous=True
p('RESERVATION',True,style='Heading 1')
p('These responses are based on information presently available and are subject to completion of Respondent’s reasonable search and review. Respondent reserves the right to supplement these responses as required by the AAA Commercial Arbitration Rules and Procedural Order No. 1. Respondent’s production of a document is not an admission as to its relevance, authenticity, admissibility, or interpretation, nor a waiver of any applicable objection or protection.')
p('Respectfully submitted,',italic=True)
p('')
p('CALDWELL BRIGGS & MORROW LLP',True)
p('')
p('By: ____________________________________')
p('Thomas Morrow, Esq. / Ava Chen, Esq.')
p('One Federal Street, Suite 3600')
p('Boston, MA 02110')
p('Counsel for Respondent Aldersgate Capital Partners LLC')

# Core properties
doc.core_properties.title='Respondent Aldersgate Capital Partners LLC’s Objections and Responses to Claimant’s First Requests for Production'
doc.core_properties.subject='AAA Case No. 01-24-0003917'
doc.core_properties.author='Caldwell Briggs & Morrow LLP (Draft)'
doc.save(out)
print(out)
