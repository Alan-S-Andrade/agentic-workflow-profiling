from docx import Document
from docx.shared import Inches, Pt, RGBColor
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.enum.table import WD_TABLE_ALIGNMENT, WD_CELL_VERTICAL_ALIGNMENT
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.enum.section import WD_SECTION
from docx.enum.style import WD_STYLE_TYPE
from docx.enum.text import WD_BREAK

OUT='/workspace/output/permit-application-narrative.docx'
doc=Document()
sec=doc.sections[0]
sec.top_margin=Inches(.72); sec.bottom_margin=Inches(.68); sec.left_margin=Inches(.82); sec.right_margin=Inches(.82)
sec.header_distance=Inches(.32); sec.footer_distance=Inches(.32)

# Palette
NAVY='17365D'; BLUE='1F4E79'; PALE='D9EAF4'; LIGHT='EEF3F8'; GRAY='666666'; BORDER='9EADBA'
styles=doc.styles
normal=styles['Normal']; normal.font.name='Arial'; normal.font.size=Pt(9.5); normal.font.color.rgb=RGBColor(35,43,50)
normal.paragraph_format.space_after=Pt(5); normal.paragraph_format.line_spacing=1.08
for nm,size,color in [('Title',25,NAVY),('Heading 1',16,NAVY),('Heading 2',12,BLUE),('Heading 3',10.5,BLUE)]:
    st=styles[nm]; st.font.name='Arial'; st.font.size=Pt(size); st.font.bold=True; st.font.color.rgb=RGBColor.from_string(color)
    st.paragraph_format.space_before=Pt(12 if nm!='Title' else 0); st.paragraph_format.space_after=Pt(5)
    st.paragraph_format.keep_with_next=True
# small table style
if 'Table Text' not in styles:
    st=styles.add_style('Table Text',WD_STYLE_TYPE.PARAGRAPH)
else: st=styles['Table Text']
st.font.name='Arial'; st.font.size=Pt(8); st.paragraph_format.space_after=Pt(0); st.paragraph_format.line_spacing=1.0

# header / footer
header=sec.header.paragraphs[0]
header.alignment=WD_ALIGN_PARAGRAPH.RIGHT
r=header.add_run('COLDSTREAM PROCESSING LLC  |  WPDES RENEWAL SUPPLEMENT')
r.font.name='Arial'; r.font.size=Pt(8); r.font.bold=True; r.font.color.rgb=RGBColor.from_string(BLUE)
footer=sec.footer.paragraphs[0]
footer.alignment=WD_ALIGN_PARAGRAPH.CENTER
rr=footer.add_run('Permit No. WI-0058234-01  •  Draft narrative supplement  •  Page ')
rr.font.name='Arial'; rr.font.size=Pt(8); rr.font.color.rgb=RGBColor.from_string(GRAY)
fld=OxmlElement('w:fldSimple'); fld.set(qn('w:instr'),'PAGE'); footer._p.append(fld)

# helpers
def shade(cell, fill):
    tcPr=cell._tc.get_or_add_tcPr(); shd=OxmlElement('w:shd'); shd.set(qn('w:fill'),fill); tcPr.append(shd)
def set_cell_margins(cell, top=70, start=80, bottom=70, end=80):
    tc=cell._tc; tcPr=tc.get_or_add_tcPr(); mar=tcPr.first_child_found_in('w:tcMar')
    if mar is None: mar=OxmlElement('w:tcMar'); tcPr.append(mar)
    for m,v in [('top',top),('start',start),('bottom',bottom),('end',end)]:
        el=mar.find(qn('w:'+m))
        if el is None: el=OxmlElement('w:'+m); mar.append(el)
        el.set(qn('w:w'),str(v)); el.set(qn('w:type'),'dxa')
def set_repeat_table_header(row):
    trPr=row._tr.get_or_add_trPr(); rep=OxmlElement('w:tblHeader'); rep.set(qn('w:val'),'true'); trPr.append(rep)
def set_cell_text(cell, text, bold=False, color=None, size=8):
    cell.text=''
    p=cell.paragraphs[0]; p.style='Table Text'
    r=p.add_run(str(text)); r.bold=bold; r.font.name='Arial'; r.font.size=Pt(size)
    if color: r.font.color.rgb=RGBColor.from_string(color)
    cell.vertical_alignment=WD_CELL_VERTICAL_ALIGNMENT.CENTER
    set_cell_margins(cell)
def table(headers, rows, widths=None, font=8):
    t=doc.add_table(rows=1, cols=len(headers)); t.alignment=WD_TABLE_ALIGNMENT.CENTER; t.style='Table Grid'
    t.autofit=False
    hdr=t.rows[0]; set_repeat_table_header(hdr)
    for i,h in enumerate(headers):
        set_cell_text(hdr.cells[i],h,True,'FFFFFF',font); shade(hdr.cells[i],NAVY)
    for row in rows:
        cells=t.add_row().cells
        for i,val in enumerate(row):
            set_cell_text(cells[i],val,False,None,font)
            if len(t.rows)%2==0: shade(cells[i],'F5F8FA')
    if widths:
        total=sum(widths); scale=min(1.0,6.85/total)
        for row in t.rows:
            for i,w in enumerate(widths): row.cells[i].width=Inches(w*scale)
    doc.add_paragraph().paragraph_format.space_after=Pt(0)
    return t
def para(text='',boldlead=None,style=None,italic=False):
    p=doc.add_paragraph(style=style)
    if boldlead and text.startswith(boldlead):
        r=p.add_run(boldlead); r.bold=True; p.add_run(text[len(boldlead):])
    else:
        r=p.add_run(text); r.italic=italic
    return p
def bullet(text, level=0):
    p=doc.add_paragraph(style='List Bullet' if level==0 else 'List Bullet 2'); p.paragraph_format.space_after=Pt(2); p.add_run(text); return p
def numbered(text):
    p=doc.add_paragraph(style='List Number'); p.paragraph_format.space_after=Pt(2); p.add_run(text); return p
def h(text,level=1): doc.add_heading(text,level=level)
def callout(title,text):
    t=doc.add_table(rows=1,cols=1); t.style='Table Grid'; c=t.cell(0,0); shade(c,'FFF2CC'); set_cell_margins(c,110,140,110,140); c.text=''
    p=c.paragraphs[0]; p.style='Normal'; r=p.add_run(title+' '); r.bold=True; r.font.color.rgb=RGBColor.from_string('7F6000'); p.add_run(text)
    doc.add_paragraph().paragraph_format.space_after=Pt(0)
def pagebreak(): doc.add_page_break()

# Cover
p=doc.add_paragraph(); p.paragraph_format.space_before=Pt(68); p.alignment=WD_ALIGN_PARAGRAPH.CENTER
r=p.add_run('WPDES PERMIT RENEWAL'); r.font.name='Arial'; r.font.size=Pt(15); r.bold=True; r.font.color.rgb=RGBColor.from_string(BLUE)
p=doc.add_paragraph(style='Title'); p.alignment=WD_ALIGN_PARAGRAPH.CENTER; p.add_run('Narrative Supplement')
p=doc.add_paragraph(); p.alignment=WD_ALIGN_PARAGRAPH.CENTER; r=p.add_run('Forms 1 and 2C filed September 27, 2024'); r.font.size=Pt(12); r.font.color.rgb=RGBColor.from_string(GRAY)
p=doc.add_paragraph(); p.paragraph_format.space_before=Pt(28); p.alignment=WD_ALIGN_PARAGRAPH.CENTER
r=p.add_run('COLDSTREAM PROCESSING LLC'); r.bold=True; r.font.size=Pt(16); r.font.color.rgb=RGBColor.from_string(NAVY)
p=doc.add_paragraph(); p.alignment=WD_ALIGN_PARAGRAPH.CENTER; p.add_run('4710 County Road FF  |  Elkton, Wisconsin 53521')
p=doc.add_paragraph(); p.alignment=WD_ALIGN_PARAGRAPH.CENTER; p.add_run('WPDES Permit No. WI-0058234-01')
p=doc.add_paragraph(); p.alignment=WD_ALIGN_PARAGRAPH.CENTER; p.add_run('Outfall 001 (process wastewater) and requested consolidation of Outfall 002 (stormwater)')
p=doc.add_paragraph(); p.alignment=WD_ALIGN_PARAGRAPH.CENTER; p.add_run('Receiving water: Oxbow Creek, tributary of the Rock River')
p=doc.add_paragraph(); p.paragraph_format.space_before=Pt(38); p.alignment=WD_ALIGN_PARAGRAPH.CENTER
r=p.add_run('Submitted to:'); r.bold=True
p=doc.add_paragraph(); p.alignment=WD_ALIGN_PARAGRAPH.CENTER; p.add_run('Wisconsin Department of Natural Resources\nSoutheast Region — Bureau of Water Quality\nAttn: Daniel J. Szymanski, Environmental Engineer\n2300 N. Dr. Martin Luther King Jr. Dr.\nMilwaukee, WI 53212')
p=doc.add_paragraph(); p.paragraph_format.space_before=Pt(20); p.alignment=WD_ALIGN_PARAGRAPH.CENTER
r=p.add_run('January 15, 2025'); r.bold=True; r.font.size=Pt(12)
p=doc.add_paragraph(); p.alignment=WD_ALIGN_PARAGRAPH.CENTER; r=p.add_run('DRAFT FOR RESPONSIBLE-OFFICIAL REVIEW AND SIGNATURE'); r.bold=True; r.font.size=Pt(9); r.font.color.rgb=RGBColor.from_string('9C0006')
pagebreak()

h('Application context and document status',1)
para('Coldstream Processing LLC (Coldstream or Permittee) submits this narrative supplement to the WPDES Forms 1 and 2C filed with WDNR on September 27, 2024, for renewal of Permit No. WI-0058234-01. WDNR granted an extension for this supplemental narrative through January 15, 2025, by email dated October 10, 2024. This document addresses the topics identified in WDNR’s August 22, 2024 pre-application conference letter and the October 10, 2024 follow-up, using the supporting records identified in Section 12.')
callout('Important record qualification:', 'Supporting materials available for this draft contain material gaps and apparent inconsistencies that must be reconciled before the responsible official certifies the application. They include a possible additional November 2022 TP limit exceedance, incomplete WET history before 2024, no E. coli results in the compiled DMR data despite the existing monthly permit requirement, no supplied 2020–2021 stormwater benchmark records, and no updated drainage-area map. These items are disclosed rather than assumed away. Section 11 identifies required verification and supplementation.')
h('Executive summary',1)
para('Coldstream processes soybean, canola, and sunflower oils at its Elkton facility. Treated process wastewater is discharged at Outfall 001 to Oxbow Creek at river mile (RM) 3.7 (42.7684°N, 88.9213°W). Outfall 002 discharges stormwater at RM 3.9 (42.7691°N, 88.9198°W), upstream of Outfall 001. Oxbow Creek is classified for Fish and Aquatic Life—Warm Water Sport Fish (WWSF) and Recreational Use (REC), and is listed as impaired for total phosphorus (TP). EPA approved the watershed TP TMDL on September 8, 2023; Coldstream’s monthly-average wasteload allocation (WLA) is 1.86 lb/day.')
for x in [
'Project Apex will increase raw-oil throughput about 22%, from 145,000 to 176,900 metric tons/year, and is projected to increase average Outfall 001 flow about 18%, from 310,000 to 365,800 gpd, and maximum daily flow from 425,000 to approximately 502,000 gpd. Annualized calendar-day throughput equivalents are approximately 397 and 485 metric tons/day, respectively; these are not measured operating-day or peak-day rates.',
'At 365,800 gpd, the existing 0.8 mg/L TP monthly average limit would correspond to 2.44 lb/day, exceeding the WLA. A 0.5 mg/L operating target corresponds to 1.53 lb/day at average projected flow, and about 1.83 lb/day at the projected maximum-month-average flow estimated by scaling the highest recent monthly average flow (372,000 gpd) by 18%. Coldstream proposes an enforceable monthly-average mass cap consistent with the WLA, with a 0.50 mg/L concentration limit/operating target at the projected maximum-month flow basis, subject to WDNR’s final derivation using authorized flows.',
'Post-expansion chronic WET critical dilution is estimated at 47.5% using the supplied 365,800-gpd average flow and 4.2-cfs 7Q10. The 2024 passing reproduction NOECs were 50%, leaving only 2.5 percentage points of margin at that projected critical dilution. WDNR should confirm the current 39% basis and the proposed permit dilution series/criterion.',
'Outfall 002 had three TPH benchmark exceedances in eight supplied storm samples (18.2, 22.7, and 16.1 mg/L versus 15 mg/L). Corrective measures include OWS refurbishment, stronger drain-valve controls, drip pans, more frequent dry sweeping, inspections, and training. The latest two supplied results were below benchmark, but the record through 2024 remains ongoing.',
'The antidegradation record supports the importance of the proposed investment and jobs, but the available engineering and economic materials do not quantify costs/feasibility for each alternative (reuse, land application, POTW connection, or zero discharge). These alternatives require a final documented feasibility screen before certification. Similarly, the November 2024 thermal model predicts that the post-expansion plume extends beyond the existing mixing zone unless mitigation or a WDNR-approved modification is pursued.'
]: bullet(x)

h('1. Facility, discharge, receiving water, and existing permit',1)
para('The facility is a specialty food-grade oils and fats processing operation (SIC 2079; NAICS 311225) at 4710 County Road FF, Elkton, Wisconsin 53521. It receives crude soybean, canola, and sunflower oils by rail and truck and conducts refining, hydrogenation/interesterification, deodorization, and winterization. Facility contacts are Lena M. Kowalski, P.E., Environmental Manager, and Gerald R. Foss, CEO/Managing Member. The current permit became effective April 1, 2020, and expires March 31, 2025; timely Forms 1 and 2C were filed September 27, 2024.')
table(['Outfall','Discharge / location','Receiving water and status'],[
('001','Treated process wastewater; 42.7684°N, 88.9213°W; RM 3.7; 12-inch HDPE line with submerged diffuser.','Oxbow Creek; WWSF and REC; TP-impaired under §303(d).'),
('002','Stormwater; 42.7691°N, 88.9198°W; RM 3.9; upstream of Outfall 001.','Oxbow Creek; currently authorized under MSGP No. WI-S067831-4; consolidation requested.')],[.65,3.4,3.1],8)
para('The current permit lists design average and maximum daily system capacities of 350,000 and 475,000 gpd; the project memo and mixing-zone study use current operating/design values of 310,000 and 425,000 gpd. These are not described in the supplied permit as concentration-based effluent limits. The renewal should distinguish authorized/design capacities from actual flows and proposed post-expansion flows and reconcile the 350,000/475,000 versus 310,000/425,000 bases with WDNR.')

h('2. Total phosphorus TMDL compliance strategy',1)
h('2.1 TMDL and loading basis',2)
para('The Oxbow Creek TP TMDL was approved by EPA on September 8, 2023. Oxbow Creek’s WWSF TP criterion is 0.075 mg/L as a growing-season median. The TMDL loading capacity is 9.20 lb/day, allocated as 3.60 lb/day to point sources, 4.68 lb/day to nonpoint sources, and 0.92 lb/day as margin of safety. Coldstream’s individual WLA is 1.86 lb TP/day as a monthly average, calculated around the then-current 310,000-gpd average flow. The concentration equivalent at that flow is approximately 0.72 mg/L, not 0.8 mg/L.')
para('Loading is calculated as: TP load (lb/day) = TP concentration (mg/L) × flow (gpd) × 8.34 ÷ 1,000,000. Because WLA compliance is expressed as a monthly-average mass load, the maximum-month scenario below uses a projected monthly-average flow; the maximum daily flow is shown separately as a peak-day screening case and is not directly comparable to the monthly-average WLA.')
table(['Operating scenario','Flow basis','Load at 0.50 mg/L','Load at 0.60 mg/L','Load at 0.80 mg/L'],[
('Current average','310,000 gpd','1.29 lb/day','1.55 lb/day','2.07 lb/day'),
('Projected average','365,800 gpd','1.53 lb/day','1.83 lb/day','2.44 lb/day'),
('Projected maximum-month average (screening estimate)','438,960 gpd (372,000 × 1.18)','1.83 lb/day','2.20 lb/day','2.93 lb/day'),
('Projected maximum daily (peak-day stress case)','502,000 gpd','2.09 lb/day','2.51 lb/day','3.35 lb/day')],[2.3,1.5,1.15,1.15,1.15],7.7)
para('The 438,960-gpd maximum-month estimate scales the highest monthly average flow in the supplied DMR compilation (October 2024: 372,000 gpd) by the stated 18% project flow increase. It is a screening estimate, not a guaranteed or permit-authorized monthly average. At that estimate, 0.50 mg/L yields approximately 1.83 lb/day, just below the 1.86-lb/day WLA; the corresponding concentration threshold is approximately 0.508 mg/L. At average projected flow the equivalent concentration is approximately 0.61 mg/L. These calculations show why a 0.60 mg/L limit based only on annual-average flow would not assure compliance during the projected maximum month.')
h('2.2 Historical performance and corrective actions',2)
para('The DMR compilation shows pre-alum TP monthly averages of 1.00 mg/L (January 2023), 0.85 mg/L (March 2023), and 0.82 mg/L (June 2023), each above the 0.8 mg/L permit limit and addressed in WDNR’s April 12, 2023 Notice of Noncompliance (NON). Coldstream submitted its response and corrective action plan May 3, 2023; WDNR accepted the plan June 2, 2023, with conditions. Alum chemical phosphorus removal became operational in July 2023. Since July 2023, the supplied DMR compilation reports monthly-average TP of approximately 0.45–0.55 mg/L and no stated concentration-limit exceedance. This supports an operating target of 0.50 mg/L, but does not remove the need for an enforceable WLA-based limit and adequate high-flow margin.')
para('The historical DMR summary also calculates WLA loads above 1.86 lb/day in some high-flow months before the TMDL was approved, including harvest months in 2020–2022 and January, March, and June 2023. Those retrospective calculations are not characterized here as violations of a TMDL-based permit limit that was not yet incorporated in the permit. They demonstrate, however, that concentration compliance alone does not ensure WLA compliance when flow is high. The supplied post-approval DMR data (September 2023–November 2024) show monthly TP loads of approximately 1.08–1.60 lb/day, below 1.86 lb/day.')
callout('Record reconciliation required:', 'The DMR workbook lists November 2022 TP as 0.90 mg/L against the 0.80 mg/L monthly limit, while a note says this was not an exceedance “per DMR summary facts,” and the 2023 NON identifies only three 2023 events. If 0.90 mg/L is the certified November 2022 DMR result, it appears to be an additional permit exceedance. Coldstream will verify the original DMR, any corrected submittal, and WDNR’s record and amend the event list and response status before certification.')
h('2.3 Compliance strategy and requested permit approach',2)
for x in [
'Continue and optimize the July 2023 alum system with flow-proportional dosing, secondary containment, SCADA controls, jar testing/dose adjustment as appropriate, and monitoring of influent and effluent TP; maintain biological phosphorus optimization and revised sludge-age management.',
'Maintain the expanded WWTP design target of TP ≤0.5 mg/L monthly average, with alum dosing flexibility at higher flow and expanded filtration. The existing alum system is included in the process train; a supplemental phosphorus-removal process is not identified in the supplied expansion design.',
'Propose permit conditions that implement the 1.86-lb/day monthly-average WLA and set the concentration limit based on the maximum authorized monthly-average flow. On the present maximum-month screening estimate, 0.50 mg/L is needed to remain below the WLA; WDNR should determine the final flow basis and limit. Do not rely on 0.60 mg/L at maximum-month flows.',
'Report TP concentration, daily and monthly-average flow, and calculated mass loading monthly; review loads against an internal action level below the WLA (proposed 1.70 lb/day) to allow time for corrective action. The 1.70-lb/day level is a management trigger, not a substitute for a permit limit.',
'During harvest and expansion commissioning, increase TP sampling and review alum dose, clarifier solids capture, filtration, influent loading, and mass loading. If loading trends approach the WLA or effluent TP approaches the 0.50 mg/L target, adjust treatment and curtail production as necessary to comply.'
]: bullet(x)

h('3. Project Apex expansion and wastewater impacts',1)
h('3.1 Project scope and production / water use',2)
para('Project Apex is a $12.5 million project ($9.6 million interesterification equipment and installation and $2.9 million WWTP upgrades). It adds reactor vessels, heat exchangers, and blending tanks to the existing interesterification line, with no new process line, outfall, or discharge location. Raw-oil throughput is projected to grow 22%, from 145,000 to 176,900 metric tons/year. The annualized equivalents are approximately 397 and 485 metric tons per calendar day; actual operating-day throughput is not separately provided and varies with the five-day normal schedule and 24/7 September–November harvest surge.')
para('Current average total facility water intake is reported as approximately 485,000 gpd from two approved groundwater wells (350 and 150 gpm; combined nominal capacity about 720,000 gpd). Project water demand is expected to be met within existing well capacity through heat recovery and closed-loop cooling. The materials do not provide projected post-expansion total intake or a process/cooling/sanitary water balance. Before certification, include a revised water balance with current and projected average/peak process, cooling, and sanitary use and any expected changes in groundwater withdrawals; do not infer water use from wastewater flow alone.')
table(['Measure','Current basis','Project Apex basis','Change / note'],[
('Raw-oil throughput','145,000 metric tons/year','176,900 metric tons/year','+22%'),
('Annualized calendar-day throughput','~397 metric tons/day','~485 metric tons/day','Derived by dividing annual throughput by 365; not peak operating-day rate'),
('Outfall 001 average daily flow','310,000 gpd','365,800 gpd','+55,800 gpd; +18%'),
('Outfall 001 maximum daily flow','425,000 gpd','~502,000 gpd','+77,000 gpd; ~18%'),
('Facility water intake','~485,000 gpd','Not quantified','Existing wells reportedly have adequate rated capacity; water balance required')],[1.65,1.65,1.65,2.4],7.7)
h('3.2 Wastewater treatment train and capacity upgrades',2)
para('Existing treatment consists of a 250,000-gallon equalization basin; dissolved air flotation (DAF; one Aquaflow AF-200 unit); 400,000-gallon activated sludge aeration basin with two 75-hp surface aerators; secondary clarifier; two dual-media rapid sand filters; alum addition for chemical TP removal (operational July 2023); UV disinfection (installed August 2021); and post-aeration cascade. The post-aeration cascade enhances dissolved oxygen but is not a primary cooling process.')
table(['Planned upgrade','Scope / intended performance','Estimated cost'],[
('Second DAF','Parallel unit; doubles FOG removal capacity and provides redundancy.','$1.10 million'),
('Aeration basin expansion','Add 150,000 gallons (total 550,000) and one surface aerator; increase hydraulic and biological capacity.','$0.95 million'),
('Third tertiary sand filter','Operate in parallel with two existing filters; increase filtration capacity about 50%.','$0.55 million'),
('Piping, electrical, SCADA','Interconnections, electrical, controls integration.','$0.30 million'),
('Total WWTP expansion','Designed for 365,800-gpd average and 502,000-gpd maximum daily flows.',' $2.90 million')],[1.45,4.55,1.2],7.8)
para('The design monthly-average performance targets are BOD₅ ≤20 mg/L, TSS ≤20 mg/L, FOG ≤8 mg/L, TP ≤0.5 mg/L, and ammonia-N meeting seasonal limits with margin. These are design targets, not demonstrated post-commissioning guarantees. The materials state that BOD₅/TSS permit monthly limits are 30 mg/L; weekly-average limits 45 mg/L; daily maximum 60 mg/L. FOG limits are 10 mg/L monthly average and 15 mg/L daily maximum. Ammonia-N limits are 3.0 mg/L monthly average / 8.0 mg/L daily maximum June 1–October 31 and 6.0 / 15.0 mg/L November 1–May 31.')
h('3.3 Projected pollutant concentrations and screening mass loads',2)
para('For screening, the following applies the expansion design targets or existing permit benchmarks to projected average, maximum-month-average, and maximum-daily flows. Loads are calculated using mg/L × MGD × 8.34. For parameters without a numerical concentration target (pH, dissolved oxygen, temperature, and flow), mass loading is not applicable. Actual post-expansion pollutant concentrations cannot be verified before commissioning; daily DMRs and the project’s design specifications should be supplemented with final process design calculations.')
table(['Parameter','Basis / concentration','Projected avg flow 365,800 gpd','Projected max-month avg 438,960 gpd','Peak day 502,000 gpd'],[
('BOD₅','Design target 20 mg/L','61.0 lb/day','73.2 lb/day','83.7 lb/day'),
('BOD₅','Monthly limit 30 mg/L','91.5 lb/day','109.8 lb/day','125.6 lb/day'),
('TSS','Design target 20 mg/L','61.0 lb/day','73.2 lb/day','83.7 lb/day'),
('TSS','Monthly limit 30 mg/L','91.5 lb/day','109.8 lb/day','125.6 lb/day'),
('FOG','Design target 8 mg/L','24.4 lb/day','29.3 lb/day','33.5 lb/day'),
('FOG','Monthly limit 10 mg/L','30.5 lb/day','36.6 lb/day','41.9 lb/day'),
('TP','Target 0.50 mg/L','1.53 lb/day','1.83 lb/day','2.09 lb/day (peak-day stress only)'),
('TP','Current permit limit 0.80 mg/L','2.44 lb/day','2.93 lb/day','3.35 lb/day (peak-day stress only)'),
('Ammonia-N','Summer monthly limit 3.0 mg/L','9.16 lb/day','11.0 lb/day','12.6 lb/day'),
('Ammonia-N','Winter monthly limit 6.0 mg/L','18.31 lb/day','22.0 lb/day','25.1 lb/day')],[1.0,1.8,1.55,1.65,1.4],7.3)
para('The projected maximum-month flow of 438,960 gpd is a screening estimate derived from the October 2024 highest supplied monthly average (372,000 gpd) times 1.18. The 502,000-gpd peak flow is a maximum daily forecast and the calculated peak-day loads are not monthly-average WLA comparisons. The DMR compilation reports historical harvest season ammonia-N monthly averages at or near the summer limit: 3.0 mg/L in October 2023 and October 2024, with a reported maximum monthly average of 4.2 mg/L in November 2023 (within the winter limit). Increased biological loading makes summer/harvest nitrification a material risk. The Q2 2024 WET sample had 3.6 mg/L ammonia-N at pH 7.8 and 22.1°C; higher pH and temperature increased the un-ionized fraction.')
h('DMR baseline across permitted parameters (April 2020–November 2024)',3)
para('The compiled monthly/weekly DMR summaries report the following observed ranges. Ranges describe the supplied DMR workbook and are not substituted for source DMR verification. Mass loads for BOD₅, TSS, FOG and ammonia vary with both concentration and flow; projected loads at target/permit concentrations are shown above. No mass loading is applicable to pH, temperature or dissolved oxygen.')
table(['Parameter','Observed DMR range / record','Permit status / post-expansion basis'],[
('Flow','Monthly average 270,000–372,000 gpd; daily maximum 320,000–425,000 gpd.','Projected 365,800-gpd average / 502,000-gpd maximum daily; flow reported, no numeric concentration limit.'),
('BOD₅','Monthly average 9–26 mg/L; highest weekly average 38 mg/L; daily maximum 52 mg/L.','No exceedances reported. Design target ≤20 mg/L; monthly/weekly/daily limits 30/45/60 mg/L.'),
('TSS','Monthly average 7–22 mg/L; weekly average up to 48 mg/L; daily maximum up to 55 mg/L.','One weekly average exceedance (48 vs 45 mg/L, October 2022); otherwise reported within limits. Design target ≤20 mg/L; limits 30/45/60 mg/L.'),
('FOG','Monthly average 2–7 mg/L; daily maximum up to 11 mg/L.','No exceedances reported. Design target ≤8 mg/L; limits 10 mg/L monthly average and 15 mg/L daily maximum.'),
('TP','Monthly average 0.45–1.00 mg/L; daily maximum up to 1.40 mg/L.','Three 2023 monthly-average exceedances in NON; possible November 2022 exceedance to verify. Post-alum design target ≤0.50 mg/L; TMDL WLA governs.'),
('Ammonia-N','Monthly average 1.0–4.2 mg/L; daily maximum up to 7.5 mg/L.','No limit exceedance reported; 3.0 mg/L in October 2023 and 2024 equals summer limit. Expanded harvest loading is a risk.'),
('pH','Minimum 6.8; maximum 8.1 SU.','Within instantaneous 6.0–9.0 range in supplied data; mass loading not applicable.'),
('Temperature','Daily maxima approximately 53–93°F.','One 93°F exceedance July 14, 2023 vs 90°F summer limit; all other reported values within seasonal limits.'),
('Dissolved oxygen','Minimum recorded 5.8 mg/L; all reported monthly minima 5.8–7.9 mg/L.','Above 5.0 mg/L permit minimum in supplied data; mass loading not applicable.')
],[1.1,2.55,3.25],7.35)
para('The current permit also requires monthly hardness upstream, monthly specific conductance at Outfall 001, monthly TKN and nitrate+nitrite composites, and weekly upstream ambient temperature, dissolved oxygen and pH with quarterly reporting. The supplied workbook does not contain these data. Coldstream will check the electronic DMRs, laboratory files and quarterly ambient reports to confirm performance and identify any missed sampling/reporting; it will provide the results or disclose gaps and corrective steps. Likewise, the projected pollutant loading table above gives design-target/limit scenarios, not a claim that all post-expansion concentrations have been demonstrated.')
h('3.4 Construction sequencing and interim operation',2)
table(['Period','Production / WWTP schedule','Controls / decision gate'],[
('Q3 2025','Begin process-line and WWTP construction; install second DAF and prepare aeration expansion.','Target second DAF and third filter operational by end Q3 or early Q4 only if construction/commissioning allow. Verify actual treatment capacity before ramp.'),
('Q4 2025','Interesterification line commissioning; partial production ramp projected late Oct/early Nov at 50–75%; harvest surge coincides. WWTP construction continues.','Do not treat 50% line capacity as proof of spare WWTP capacity. Tie throughput to documented commissioning and actual flow/effluent performance; limit production to demonstrated treatment capacity.'),
('Q1 2026','Complete aeration basin expansion and third filter, commission and performance-test; full production ramp targeted by end Q1.','No full ramp until all upgrades are operational and performance tests demonstrate compliance under representative and harvest conditions.')],[1.0,3.2,3.1],7.6)
para('The project memo estimates that a 50–75% partial production ramp could increase average flows to 338,000–351,000 gpd and maximum daily flows to 463,000–488,000 gpd before the aeration basin expansion is complete. Those values may exceed the 310,000/425,000-gpd operating basis cited for the existing plant, even if the DAF and filter are available. Accordingly, Coldstream commits to a conservative capacity gate: new-line throughput will be limited to the level supported by commissioned treatment capacity and actual monitoring; if permit limits are approached or exceeded, throughput will be reduced, including suspension of the new line if needed. Equalization scheduling and temporary portable equalization/treatment may be used as supplementary measures, but will not be relied upon as a substitute for required treatment capacity. Enhanced daily effluent monitoring for BOD₅, TSS, TP, ammonia-N, and FOG is proposed during the interim period, with prompt operational response and notification as required by the permit.')

h('4. Whole-effluent toxicity (WET)',1)
h('4.1 Test results supplied for 2024',2)
para('The 2024 quarterly WET report describes chronic Ceriodaphnia dubia 7-day survival and reproduction tests, with a reported current critical dilution of 39% effluent. The compilation below reproduces the reported results. IC25 values were provided for the reproduction endpoint only; survival IC25 values were not included in the supplied report. The report’s detailed Q1 text indicates no survival effect at any concentration (≥100% survival NOEC), although its summary table’s Q1 value is  ≥100%; use the laboratory data sheets to confirm precise notation.')
table(['Test','Survival NOEC','Reproduction NOEC','Reproduction IC25','Reported criterion / outcome'],[
('Q1 Feb 2024','≥100%','50%','72%','39%; Pass'),
('Q2 May 2024','50%','25%','38%','39%; Fail'),
('Confirmation retest Jul 2024','No significant effect reported (≥100%)','50%','>100% (not calculable in range)','39%; Pass'),
('Q3 Aug 2024','≥100%','50%','68%','39%; Pass'),
('Q4 Oct 2024','≥100%','50%','75%','39%; Pass')],[1.35,1.35,1.35,1.45,1.75],7.5)
para('All five reported tests met test acceptability criteria. Q2 had pH 7.8, 22.1°C, and ammonia-N 3.6 mg/L; reproduction NOEC was 25%, below 39%, and IC25 was 38%. Q1, Q3, Q4 and the July confirmation retest each had reproduction NOEC 50%. Q4 was collected during the early harvest surge and had ammonia-N of 2.8 mg/L. The 2024 report attributes Q2 toxicity to un-ionized ammonia together with an alkyl-polyglucoside surfactant in a cleaning product introduced in April 2024.')
h('4.2 TIE Phase I, actions, and follow-up',2)
para('The May 2024 TIE Phase I manipulation results were qualitative: EDTA did not materially reduce toxicity (metals not indicated as primary); sodium thiosulfate did not reduce toxicity (oxidants not indicated); adjustment to pH 6.0 reduced toxicity while pH 7 and 8 did not; C18 solid-phase extraction reduced toxicity, supporting an organic co-toxicant; and pH adjustment with aeration produced a moderate reduction, supporting ammonia as a co-contributor. Ridgepoint identified un-ionized ammonia and the residual cleaning-product surfactant as the principal contributing factors. TIE Phase II/III were not pursued because the operational source was identified.')
para('Coldstream replaced the cleaning product with the prior formulation by May 30, 2024, and increased aeration basin dissolved-oxygen setpoints to promote nitrification. The July 2024 confirmation retest passed (reproduction NOEC 50%; IC25 >100%); Q3 and Q4 also passed. The corrective actions are maintained. Coldstream will use a formal review of Safety Data Sheets and aquatic toxicity for any future cleaning-agent/process-chemical substitution; screen changes before use where warranted; monitor ammonia and WET performance during harvest; and maintain quarterly WET testing. The renewed permit should retain quarterly testing at minimum while flow and treatment capacity change.')
h('4.3 IWC / critical dilution, expansion, and data gaps',2)
para('The permit and 2024 WET report use Qe=310,000 gpd≈0.48 cfs, Qs=4.2 cfs, IWC=0.48/(0.48+4.2)=10.26%, and a permit critical dilution of 39%. The exact arithmetic gives 4×10.26%=41.0%, not 39%; the current permit notes that 39% reflects rounding adjustments and instructs use of 39% for the current term. The application uses 39% as the operative current-permit criterion but requests WDNR to confirm or recalculate it for renewal.')
para('At proposed average flow, Qe≈0.566 cfs and IWC=0.566/(0.566+4.2)=11.88%; 4×IWC=47.5%. This is an estimated post-expansion chronic critical dilution, subject to WDNR methodology and updated flow authorization. The passing NOEC of 50% lies only 2.5 percentage points above this value; the 2024 test series used 25% and 50% adjacent concentrations, so it does not resolve the response specifically at 47.5%. Coldstream recommends an updated reasonable-potential analysis using actual authorized average/maximum flows, refined dilution steps around the projected critical dilution (e.g., additional intermediate concentrations), concurrent effluent flow data, and the 4.2-cfs 7Q10 basis. Quarterly WET, ammonia-N monitoring, and cleaning product controls should continue; consider increased frequency during initial post-expansion commissioning.')
callout('Historical WET record:', 'The supplied WET report contains 2024 tests only. It does not include individual NOEC and IC25 results for April 2020 through 2023 or any additional 2025 test before submission. The complete lab packages/WDNR Form 3400-242 reports for the entire permit cycle, including survival and reproduction NOEC/IC25 endpoints, should be recovered and appended or submitted as a clearly identified supplement. The present narrative does not represent that 2024 is the entire permit-cycle record.')

h('5. Stormwater consolidation for Outfall 002',1)
h('5.1 Drainage area, conveyance, and BMPs',2)
para('Outfall 002 drains approximately 8.2 acres: tank farm 3.1 acres; loading dock/truck staging 2.4 acres; employee parking 1.5 acres; and landscaped/grass areas 1.2 acres. Approximately 85% is impervious. Site grading directs runoff west-to-east via curb-and-gutter to a central sump, then through a coalescing-plate oil-water separator (OWS), a lined 85,000-gallon baffled detention basin, and Outfall 002. The tank farm contains twelve above-ground food-grade oil tanks with aggregate capacity approximately 2.4 million gallons. The facility is about 350 feet from Oxbow Creek.')
para('Structural controls include the OWS (installed 2015; cleaned and re-baffled October 2023, with replacement coalescing plates), the baffled detention basin, three reinforced-concrete secondary containment areas sized to at least 110% of the largest tank in each cluster, normally closed containment drain valves, and a curbed loading pad. BMPs include weekly visual inspections, annual employee training, dry cleanup/absorbents, prompt leak cleanup, drip pans under transfer connections and valve manifolds, continuous operator observation of loading/unloading, bi-weekly tank-farm dry sweeping (increased from monthly), pre-storm inspections, quarterly OWS inspections (increased from semiannual), and lock-out/tag-out with second-person verification for containment drain releases. SWPPP and SPCC Plan were updated, with the SPCC Plan last updated February 15, 2024 and PE-certified.')
h('5.2 Monitoring results and exceedances',2)
para('The supplied stormwater summary reports eight qualifying storm samples from 2022–2024, sampled during precipitation events of at least 0.1 inch after at least 72 hours antecedent dry period. Parameters were TPH, TSS, pH, COD and visual sheen/discoloration. The TPH benchmark was 15 mg/L.')
table(['Sample date','Rain (in.)','TPH mg/L','TSS mg/L','pH','COD mg/L','Visual observation'],[
('Mar. 15, 2022','0.62','18.2*','42','7.1','68','Slight sheen'),
('Sep. 8, 2022','0.48','9.4','28','7.3','45','No sheen; clear'),
('Mar. 22, 2023','0.55','11.8','35','7.0','52','No sheen; slight turbidity'),
('Sep. 14, 2023','0.71','22.7*','51','7.2','74','Oil sheen'),
('Mar. 11, 2024','0.39','8.6','24','7.4','38','No sheen; clear'),
('Jun. 4, 2024','0.83','16.1*','31','7.1','56','Faint iridescence'),
('Sep. 19, 2024','0.44','7.3','19','7.2','33','No sheen; clear'),
('Oct. 28, 2024','0.37','5.9','16','7.3','29','No sheen; clear')],[1.05,.7,.72,.72,.55,.75,2.35],7.2)
para('*Exceeds 15 mg/L TPH benchmark. Three of eight results (37.5%) exceeded: March 2022, September 2023, June 2024. The summary reports all TSS, pH and COD results within applicable benchmark ranges; numeric benchmarks for those parameters were not reproduced in the supplied summary. Results declined after OWS overhaul and source-control improvements; the two latest samples were below benchmark. An exceedance remains a corrective-action matter and will not be erased by permit consolidation.')
para('March 2022 investigation found about 30% coalescing-plate fouling and surface oil staining near a tank farm valve manifold; plates were cleaned and pavement cleaned. September 2023 investigation found renewed fouling and a partially open containment drain valve that allowed a small quantity of oil-contaminated rainwater into the stormwater conveyance during a controlled release; the OWS was fully cleaned/re-baffled, valve procedures were revised to require LOTO and second-operator verification, and personnel retrained. June 2024 had no identified spill or malfunction; first-flush mobilization after approximately 19 dry days was suspected. Coldstream increased dry-sweep frequency and added pre-storm screening. No supplied material reports an oil release directly to Oxbow Creek; the September 2023 event did enter the stormwater conveyance and must be described as such.')
h('5.3 Requested individual-permit provisions',2)
for x in [
'Consolidate Outfall 002 only when the renewed individual permit becomes effective and WDNR confirms coverage transition; maintain MSGP compliance until then.',
'Retain semi-annual qualifying-storm monitoring for TPH, TSS, pH and COD plus visual observation for sheen/discoloration. Coldstream proposes a 15 mg/L TPH benchmark with a tiered investigation/BMP response and quarterly sampling after consecutive exceedances; WDNR should decide whether the individual permit should instead include a numeric effluent limit and define sampling frequency, benchmark values, and corrective-action milestones.',
'Continue SWPPP and SPCC Plan maintenance, weekly visual inspections, quarterly OWS inspections, documented cleanout/maintenance, stormwater training, loading/unloading controls, closed drain valves and secondary verification, plus public notice/reporting as required.',
'Retain and complete corrective actions associated with all three TPH exceedances. Evaluate whether more frequent TPH sampling is appropriate until a sustained below-benchmark trend is demonstrated.'
]: bullet(x)
callout('Completeness of stormwater package:', 'The supplied data table covers 2022–2024 and does not establish the complete monitoring record for the entire MSGP authorization term; it also does not provide an updated site map showing impervious/pervious areas, flow paths, and controls. Obtain and append all benchmark and corrective-action monitoring records for the full MSGP coverage period (including 2020–2021 if applicable, or document why none were required/collected), the current site map, and MSGP annual reports/corrective-action documentation before certification.')

h('6. Antidegradation analysis under NR 207',1)
para('The proposed expansion increases flow and therefore TP mass loading at an unchanged concentration to a waterbody impaired for TP. At 0.5 mg/L, the projected average load rises from approximately 1.29 lb/day at 310,000 gpd to approximately 1.53 lb/day at 365,800 gpd, an increase of approximately 0.24 lb/day (about 19%); this is within the 1.86-lb/day WLA at average flow but reduces the margin. At the current 0.8 mg/L permit limit, projected average loading would be 2.44 lb/day, exceeding the WLA by approximately 0.58 lb/day (31%). At the projected maximum-month flow screening estimate, a 0.5 mg/L concentration corresponds to 1.83 lb/day, close to the WLA. The TMDL WLA was assigned using current permitted flow; this application does not presume an increased allocation.')
h('6.1 Important social or economic development',2)
para('Project Apex is a $12.5 million capital investment, of which approximately $9.6 million is processing-line expansion and $2.9 million is WWTP upgrades. It is intended to respond to growing demand from bakery and food-manufacturing customers for specialty fats and to maintain Coldstream’s competitive position. The company reports approximately $47.3 million in FY2024 revenue, 118 existing full-time employees plus 22 seasonal employees, and approximately 15 additional full-time positions associated with the expansion (projected total full-time employment about 133). This represents local industrial investment, employment, and continued food-ingredient manufacturing activity in the Elkton area. These facts support the importance of the development; they do not substitute for a quantified local economic-impact analysis. Before signature, Coldstream should append available evidence on new jobs, wage/benefit levels, local procurement/tax effects, market demand, and the consequence of not proceeding, while avoiding unsupported projections.')
h('6.2 Practicable alternatives and impact reduction',2)
para('Coldstream has considered the following alternatives on the presently available record. A final NR 207 submittal should add engineering feasibility and lifecycle cost information, especially for options for which the materials provide no cost or site-specific feasibility analysis.')
table(['Alternative','Preliminary assessment / impact-reduction approach','Status / further work'],[
('No expansion / no-action baseline','Avoids the incremental flow and loading but does not meet the stated customer-demand/capacity objective; leaves existing operations and WLA obligations unchanged.','Document commercial and employment consequences and the no-project baseline.'),
('Process efficiency / source reduction','New line incorporates heat recovery and closed-loop cooling; project flow increase (18%) is less than throughput increase (22%). Further water reuse, segregation, reduced washwater, and source phosphorus controls could reduce discharge.','Quantify water balance, water reuse potential, TP source reduction and incremental costs.'),
('Reuse / recycle or zero-liquid discharge','Could reduce or eliminate discharge, but requires storage, treatment, concentrate/residual handling and integration with food-grade processes.','No feasibility or cost study supplied; evaluate technically and economically.'),
('Land application','Could redirect treated effluent from Oxbow Creek, subject to land availability, seasonal storage, agronomic limits, soils, groundwater, nutrients, permitting and hauling/pipeline costs.','No site-specific land inventory or cost/feasibility study supplied; screen with WDNR/landowners.'),
('Connection to POTW','Potential alternative to surface discharge if a receiving POTW has capacity and accepts industrial high-strength/oily wastewater.','No POTW capacity, pretreatment acceptance, connection distance, or cost information supplied; obtain written inquiry/response.'),
('Treatment technology / offsetting loads','Planned second DAF, larger aeration basin, third filter, continuing alum and target TP ≤0.5 mg/L address treatment capacity and loading. Additional TP polishing or flow reduction may further offset mass.','Finalize design guarantees, pilot/jar tests if appropriate, lifecycle costs, and mass-load performance at peak-month flow.'),
('Operational flow management','Equalization, batch scheduling, staged production, production reduction during critical conditions, and enhanced monitoring can limit peak loads.','Commitment to restrict production to demonstrated WWTP capacity; quantify effect on flow/load and operating cost.')
],[1.45,3.75,2.0],7.3)
para('On the current design, Coldstream selects treatment upgrades, process-efficiency features, flow management and a 0.50 mg/L TP target as practicable measures. The record does not establish that land application, POTW connection, water reuse, or zero discharge are impracticable; those alternatives are identified for additional screening rather than dismissed without evidence. No water-quality trading or adaptive-management credit is requested in this application.')
h('6.3 Highest applicable requirements',2)
para('Coldstream commits to meet all applicable technology-based limits, water-quality-based limits, and the TMDL WLA in the renewed permit. The current permit includes BOD₅, TSS, FOG, pH, temperature, TP, dissolved oxygen and seasonal ammonia-N requirements; the TMDL requires TP limits consistent with 1.86 lb/day monthly-average WLA. Coldstream proposes continued optimization and operation of the alum system and expansion upgrades, a 0.50 mg/L TP design/operating target, mass-loading reporting, quarterly WET tests, continued ammonia monitoring, and maintenance of treatment and spill controls. Construction and commissioning do not excuse compliance; production will be constrained as required to maintain permit conditions. WDNR should derive the final flow-based TP limit and any compliance schedule based on the final permitted flow and applicable regulations.')
para('Because the receiving water is impaired for the pollutant whose loading will increase, Coldstream recognizes heightened scrutiny under NR 207.04, public notice and comment, and the likelihood of a public hearing. The analysis will be available for public review; Coldstream will provide supporting calculations and respond to agency and public comments, including those from the Oxbow Creek Environmental Alliance (OCEA).')

h('7. Thermal mixing zone and temperature',1)
para('The November 2024 CORMIX Version 12.0 study evaluated Outfall 001 at Oxbow Creek’s 7Q10 of 4.2 cfs. It reports current maximum daily flow of 425,000 gpd at 89°F yielding a plume within the existing 50-foot downstream × 15-foot lateral thermal mixing zone (about 38 feet long and 11 feet wide). At projected 502,000-gpd maximum daily flow and 89°F, the plume extends about 62 feet downstream (12 feet beyond the approved boundary), about 14 feet wide, with approximately 20% cross-sectional occupation at 50 feet. At 93°F, the modeled extent is 84 feet and width 15 feet, with about 24% cross-sectional occupation at 50 feet. Current seasonal effluent limits are 90°F June–September and 70°F October–May. One 93°F exceedance occurred July 14, 2023 during extreme heat and cooling tower fan failure; the fan was repaired the same day and enhanced preventive maintenance was implemented.')
para('The existing authorization is 50 feet downstream and 15 feet laterally, with a maximum 25% cross-sectional area/volume and no fish-passage barrier. The post-expansion model does not fit the current downstream extent. Coldstream has not completed a thermal mitigation selection and does not ask WDNR to treat the modeled 62/84-foot plume as presently authorized. Before increased thermal loading, Coldstream will either implement and verify mitigation sufficient to meet the existing zone or seek WDNR approval of an NR 106 mixing-zone modification supported by final modeling, field temperature measurements, designated-use and passage assessment, and cross-sectional criteria. Additional options identified for study include cooling tower upgrade, effluent heat exchange/cooling, diffuser redesign, and operational flow management. The existing post-aeration cascade is not thermal mitigation.')
callout('Model/permit basis to confirm:', 'The current permit describes a submerged multi-port diffuser, while the mixing-zone study models a single-port diffuser. The study’s current flow (425,000 gpd) also differs from the current permit’s stated design maximum daily capacity (475,000 gpd). Confirm as-built diffuser configuration and evaluate the approved/design flow basis before relying on the model or proposing zone dimensions.')

h('8. Recreational use, UV disinfection, and pathogen monitoring',1)
para('Oxbow Creek has a REC designation. The facility converted from chlorination/dechlorination to UV disinfection on August 15, 2021. The current permit states that routine TRC monitoring is not required while UV is operated and requires TRC capability/monitoring if chlorination is resumed as backup. Coldstream supports removing routine TRC monitoring while UV remains the disinfection method, while retaining appropriate backup TRC requirements if chemical disinfection is used.')
para('The current permit’s Special Condition S.7(e) requires monthly Outfall 001 E. coli monitoring (EPA Method 1603 or equivalent) and monthly geometric-mean reporting, although no numeric effluent limit is set. The supplied DMR compilation contains no E. coli or fecal-coliform results for April 2020–November 2024 and notes that no results appear in DMR submittals. Coldstream therefore cannot confirm from the supplied record that monthly E. coli monitoring was performed or that pathogen levels are adequate. This is a potential monitoring/reporting gap; the archived laboratory data, electronic DMR submissions, and UV logs must be checked and any missed required sampling/reporting discussed with WDNR.')
para('Coldstream proposes to continue monthly E. coli monitoring and geometric-mean reporting in the renewed permit, with no requested numeric limit at this time absent data supporting one. Coldstream will provide available UV dose, lamp intensity, UV transmittance, maintenance, alarms, and dose records (current permit specifies a minimum 40 mJ/cm²), and will promptly begin/restore monthly sampling if records confirm a gap. No pathogen data supplied here support a claim of adequate pathogen reduction. If WDNR prefers fecal coliform or another indicator, Coldstream will follow the Department’s approved method and frequency.')

h('9. Noncompliance history and status',1)
para('The table below summarizes the noncompliance events identified in the supplied NON/response, DMR compilation and stormwater summary through November 2024. Events under separate stormwater authorization and WET pass/fail triggers are included. The potential November 2022 TP discrepancy is separated and not characterized as confirmed pending original DMR verification.')
table(['Date / parameter','Reported condition','Cause and response / present status'],[
('Week ending Oct. 15, 2022 — TSS, Outfall 001','Weekly average 48 mg/L vs 45 mg/L; monthly average/daily maximum were below limits.','Secondary clarifier mechanical failure. 24-hour notification and 5-day follow-up filed; repair completed within 72 hours. DMR compilation reports no recurrence; resolved.'),
('Nov. 2022 — TP, Outfall 001 (verify)','DMR workbook lists monthly average 0.90 mg/L vs 0.80 mg/L; workbook also contains a conflicting note and this event is absent from 2023 NON.','Reconcile certified DMR/correction and WDNR file; determine notification/corrective action and disclose corrected status. Potential additional exceedance.'),
('Jan. 2023 — TP, Outfall 001','1.00 mg/L vs 0.80 mg/L monthly average.','Higher-phospholipid soybean feedstock plus cold-weather reduced biological uptake. Alum system installed July 2023; included in Apr. 12 NON and May 3 response. WDNR accepted plan June 2, 2023.'),
('Mar. 2023 — TP, Outfall 001','0.85 mg/L vs 0.80 mg/L monthly average.','Elevated feedstock phosphorus and seasonally reduced biological removal; alum system installed July 2023; NON corrective action addressed.'),
('Jun. 2023 — TP, Outfall 001','0.82 mg/L vs 0.80 mg/L monthly average.','Temporary upset in sludge age/wasting optimization; alum system installed July 2023; NON corrective action addressed.'),
('Jul. 14, 2023 — temperature, Outfall 001','93°F vs 90°F summer daily maximum.','Extreme heat (>100°F ambient) and cooling-tower fan failure; fan repaired same day, event reported, preventive maintenance enhanced. Resolved.'),
('May 2024 — chronic WET, Outfall 001','Reproduction NOEC 25% and IC25 38%, below 39% critical dilution.','TIE Phase I attributed to un-ionized ammonia and new cleaning surfactant. Product replaced; aeration/nitrification adjusted. July confirmation retest and Q3/Q4 passed. Resolved; continue quarterly testing.'),
('Mar. 2022 — TPH, Outfall 002','18.2 mg/L vs 15 mg/L MSGP benchmark.','OWS fouling and tank-farm surface staining; plates cleaned and pavement cleaned. Corrective actions continue.'),
('Sep. 2023 — TPH, Outfall 002','22.7 mg/L vs 15 mg/L MSGP benchmark; sheen observed.','OWS fouling and partially open containment drain allowed oil-contaminated rainwater into storm conveyance. OWS re-baffled/replaced plates; LOTO/second-check valve protocol and retraining.'),
('Jun. 2024 — TPH, Outfall 002','16.1 mg/L vs 15 mg/L MSGP benchmark.','No spill/upset identified; first flush after dry period suspected. Increased sweeping and pre-storm inspection. Latest Sep/Oct results below benchmark; continue monitoring.')
],[1.4,2.25,3.45],7.2)
para('The supplied DMR compilation reports no limit exceedances for BOD₅, FOG, pH, dissolved oxygen or ammonia-N through November 2024. TSS was otherwise reported compliant; ammonia-N approached its 3.0 mg/L summer monthly average limit in October 2023 and October 2024, and was 4.2 mg/L in November 2023 under the less stringent winter limit. Flow is reported in the permit and compilation; no numeric flow effluent limit is identified in the permit table. Absence of E. coli, hardness, specific conductance, TKN, nitrate+nitrite and ambient-monitoring results from the supplied workbook does not by itself establish that required monitoring was missed, but each is a records gap that must be checked against submitted DMRs, lab files and quarterly reports; any missed monitoring or reporting must be disclosed and addressed. The same applies to historic WET and the full-period MSGP stormwater record.')

h('10. Proposed permit elements and requested WDNR determinations',1)
for x in [
'Reflect Outfall 001 projected average and maximum daily flows only on a basis WDNR approves after review of final WWTP design, capacity and water balance; retain flow monitoring and monthly mass-load reporting.',
'Incorporate the TP WLA of 1.86 lb/day as a monthly-average mass basis, with concentration limits derived from the final authorized monthly-average flow. Coldstream’s present design/operating target is 0.50 mg/L; the application does not request an increase in WLA.',
'Retain applicable technology- and water-quality-based limits; review ammonia limits and reasonable potential in light of harvest-season trend and expansion; continue quarterly WET and monthly E. coli monitoring.',
'For temperature, retain current seasonal end-of-pipe limits unless WDNR determines otherwise; do not authorize expanded thermal mixing zone dimensions without NR 106 analysis and public process. Address flow changes by mitigation or a formally approved mixing-zone modification.',
'Consolidate Outfall 002 only with facility-specific stormwater monitoring and corrective-action conditions, after full MSGP record and site map review; retain the 15 mg/L TPH benchmark as a proposed benchmark, not an assumed effluent limit, unless WDNR establishes a numeric limit.',
'Include a staged construction/commissioning framework that prohibits a production ramp beyond demonstrated WWTP treatment capacity and requires additional monitoring and throughput reductions when necessary for compliance.'
]: bullet(x)

h('11. Outstanding verification and supplemental materials before certification',1)
para('The supporting records allow a substantive response to every topic in WDNR’s conference letter, but several requested items are not established by the materials provided for this draft. To avoid an incomplete or inaccurate certification, Coldstream will reconcile and provide the following with the final narrative or promptly as a clearly identified supplement:')
for x in [
'Confirm original/corrected November 2022 TP DMR (0.90 mg/L apparent exceedance), reporting/notification, cause, corrective action and WDNR status; update the NON history as appropriate.',
'Obtain the complete WET history for April 2020 through 2023 and any tests through the application submission date, with all individual survival/reproduction NOEC and IC25 data, full lab reports and result-notification dates. Confirm any response/retest deadlines for Q2 2024.',
'Locate all monthly E. coli data and UV dose/intensity/UVT records, or disclose any missed monitoring/reporting and provide a corrective plan. Also retrieve monthly hardness, specific conductance, TKN, nitrate+nitrite, and weekly upstream ambient temperature/DO/pH and quarterly reports required by S.7; the supplied workbook includes none of these data.',
'Provide 2020–2021 MSGP stormwater benchmark/corrective-action records and all annual reports; provide an updated Outfall 002 map depicting impervious/pervious surfaces, drainage paths, conveyances, BMPs and outfall.',
'Provide a current and projected detailed water balance separated into process, cooling and sanitary uses; final daily/peak production rates; final WWTP engineering design and performance basis; and a schedule tying production increments to commissioned unit processes.',
'Reconcile flow capacities in permit (350,000/475,000 gpd) versus project/mixing-zone materials (310,000/425,000 gpd); confirm outfall diffuser as-built configuration (multi-port in permit versus single-port model); request updated post-expansion thermal modeling/mitigation analysis.',
'Complete the site-specific alternatives engineering/cost evaluation for water reuse, land application, POTW connection, zero discharge and further treatment, and provide supporting local economic development documentation for NR 207.',
'Confirm and provide the 2023 alum system compliance verification report required by WDNR’s June 2, 2023 acceptance letter, including 30 consecutive days data and dosing/operating information, if not already on file.',
'Update monitoring through the actual January 15, 2025 submission date and identify any December 2024/January 2025 data or subsequent WET, TPH, permit-limit or reporting events; the supplied DMR workbook ends November 2024.'
]: bullet(x)

h('12. Supporting documents and closing',1)
para('This narrative is based on the following records supplied for the renewal: (1) WDNR pre-application conference letter dated August 22, 2024; (2) WDNR October 10, 2024 email extending the narrative submission date; (3) current WPDES Permit No. WI-0058234-01; (4) Project Apex expansion/wastewater memorandum dated November 18, 2024; (5) DMR summary workbook covering April 2020–November 2024; (6) Ridgepoint 2024 WET Testing Summary Report; (7) Ridgepoint Mixing Zone Evaluation and Thermal Plume Modeling Study dated November 2024; (8) Stormwater Monitoring Data and SPCC Plan Summary dated December 2024; (9) Oxbow Creek TP TMDL Fact Sheet (EPA approval September 8, 2023); and (10) WDNR NON dated April 12, 2023, Coldstream response dated May 3, 2023, and WDNR acceptance letter dated June 2, 2023. These references identify the supporting record; they do not imply that missing maps, historical lab records, or other materials listed in Section 11 have been submitted.')
para('Coldstream requests WDNR review this narrative with the filed Forms 1 and 2C and supporting reports, determine the renewed permit limits and monitoring conditions, and advise on the supplementation schedule for the identified records. Coldstream recognizes that the application and technical analysis will be subject to public notice and comment and that a hearing may be held. Coldstream will continue to comply with its existing permit and MSGP coverage, maintain corrective actions, and manage Project Apex so production increases do not outpace demonstrable treatment capacity or result in noncompliance.')

h('Certification',1)
para('I certify under penalty of law that this document and all attachments were prepared under my direction or supervision in accordance with a system designed to assure that qualified personnel properly gather and evaluate the information submitted. Based on my inquiry of the person or persons who manage the system, or those persons directly responsible for gathering the information, the information submitted is, to the best of my knowledge and belief, true, accurate, and complete. I am aware that there are significant penalties for submitting false information, including the possibility of fine and imprisonment for knowing violations.')
para('This certification should be executed only after the record-reconciliation items in Section 11 are resolved or expressly identified in a supplemental submission.')
p=doc.add_paragraph(); p.paragraph_format.space_before=Pt(12); p.add_run('COLDSTREAM PROCESSING LLC').bold=True
para('By: __________________________________________')
para('Name: Gerald R. Foss')
para('Title: CEO / Managing Member')
para('Date: ________________________________________')
para('Environmental contact: Lena M. Kowalski, P.E., Environmental Manager\n4710 County Road FF, Elkton, WI 53521\nPhone: (608) 555-0147  |  Email: lkowalski@coldstreamprocessing.com')

# Keep table rows together where possible, set document core properties
doc.core_properties.title='WPDES Permit Renewal Narrative Supplement — Coldstream Processing LLC'
doc.core_properties.subject='Permit No. WI-0058234-01; Outfalls 001 and 002'
doc.core_properties.author='Coldstream Processing LLC'
doc.core_properties.keywords='WPDES, renewal, narrative, TMDL, WET, stormwater, antidegradation'
# Set table cell font consistency and prevent splitting rows
for t in doc.tables:
    for row in t.rows:
        trPr=row._tr.get_or_add_trPr(); cant=OxmlElement('w:cantSplit'); trPr.append(cant)

doc.save(OUT)
print(OUT)
