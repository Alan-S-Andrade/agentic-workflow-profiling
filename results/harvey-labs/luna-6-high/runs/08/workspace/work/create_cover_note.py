from docx import Document
from docx.shared import Inches, Pt, RGBColor
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.enum.section import WD_SECTION
from docx.oxml import OxmlElement
from docx.oxml.ns import qn

out='output/cover-note.docx'
d=Document()
sec=d.sections[0]
sec.top_margin=Inches(0.68); sec.bottom_margin=Inches(0.68)
sec.left_margin=Inches(0.82); sec.right_margin=Inches(0.82)

# House style
styles=d.styles
normal=styles['Normal']
normal.font.name='Aptos'
normal.font.size=Pt(10.5)
normal.font.color.rgb=RGBColor(35,45,58)
normal.paragraph_format.space_after=Pt(6)
normal.paragraph_format.line_spacing=1.08

# Header
header=sec.header
h=header.paragraphs[0]
h.alignment=WD_ALIGN_PARAGRAPH.LEFT
h.paragraph_format.space_after=Pt(2)
r=h.add_run('PINNACLE BASIN ENERGY LLC')
r.bold=True; r.font.name='Aptos Display'; r.font.size=Pt(13); r.font.color.rgb=RGBColor(24,55,89)
r=h.add_run('   |   COMMERCIAL & OPERATIONS')
r.font.name='Aptos'; r.font.size=Pt(8.5); r.font.color.rgb=RGBColor(92,109,126)
# bottom border under header
pPr=h._p.get_or_add_pPr(); pBdr=OxmlElement('w:pBdr'); bottom=OxmlElement('w:bottom'); bottom.set(qn('w:val'),'single'); bottom.set(qn('w:sz'),'8'); bottom.set(qn('w:space'),'5'); bottom.set(qn('w:color'),'183759'); pBdr.append(bottom); pPr.append(pBdr)

# Footer with page number field
footer=sec.footer
fp=footer.paragraphs[0]
fp.alignment=WD_ALIGN_PARAGRAPH.RIGHT
fp.paragraph_format.space_before=Pt(2)
r=fp.add_run('PBE-MSA-2025-0074  |  '); r.font.name='Aptos'; r.font.size=Pt(8); r.font.color.rgb=RGBColor(110,120,130)
fld=OxmlElement('w:fldSimple'); fld.set(qn('w:instr'),'PAGE'); fp._p.append(fld)

p=d.add_paragraph(); p.paragraph_format.space_before=Pt(10); p.paragraph_format.space_after=Pt(8)
r=p.add_run('June 13, 2025'); r.font.size=Pt(10.5)

for line in ['Brenna Salcido, Partner','Caldera Ibanez LLP','301 Spring Park Dr., Suite 400','Midland, TX 79705']:
    p=d.add_paragraph(line); p.paragraph_format.space_after=Pt(0)
p=d.add_paragraph(); p.paragraph_format.space_before=Pt(8); p.paragraph_format.space_after=Pt(8)
r=p.add_run('Re: '); r.bold=True; r.font.color.rgb=RGBColor(24,55,89)
r=p.add_run('Master Service Agreement No. PBE-MSA-2025-0074 — Pinnacle Counter-Turn'); r.bold=True

p=d.add_paragraph('Dear Ms. Salcido:')
p.paragraph_format.space_after=Pt(8)
p=d.add_paragraph('Thank you for Redrock’s June 2 markup and your accompanying letter. Enclosed is Pinnacle’s counter-turn, marked against Redrock’s markup. We appreciate the constructive approach reflected in your submission and have addressed the principal business and risk-allocation points below. Our proposed language is intended to support a workable, durable arrangement for the parties’ wellsite construction, flowback, and fluid-hauling services.')


def heading(text):
    p=d.add_paragraph()
    p.paragraph_format.space_before=Pt(8); p.paragraph_format.space_after=Pt(3); p.paragraph_format.keep_with_next=True
    r=p.add_run(text); r.bold=True; r.font.name='Aptos Display'; r.font.size=Pt(11); r.font.color.rgb=RGBColor(24,55,89)
    return p

def para(text):
    p=d.add_paragraph(text)
    p.paragraph_format.keep_together=True
    return p

heading('Section 7 — Payment')
para('Pinnacle proposes Net-35 from receipt of a properly documented invoice. This is a compromise between the parties’ positions that recognizes Redrock’s working-capital needs while allowing a reasonable period for invoice review and processing. We have also included interest on past-due undisputed amounts at the lesser of 1.0% per month or the maximum rate permitted by applicable law, expressly referencing Texas Finance Code §302.001 and including a savings provision.')
para('We accept ten business days’ prior written notice before an offset. To address bona fide invoice disputes without delaying payment of undisputed amounts, the draft permits withholding up to 150% of the bona fide disputed amount on the affected invoice until resolution, with undisputed portions remaining payable under the agreed payment schedule.')

heading('Section 8 — Rates and Rate Adjustments')
para('We accept the CPI-U as the objective index but propose a 3.5% annual cap and January 1, 2027 as the first adjustment date, with no CPI adjustment before that date. The adjustment is measured using the CPI-U change for the twelve months ending October 31 of the preceding year. The fixed-rate period and advance measurement date provide both parties with time to budget and plan for any adjustment. At the $185.00 blended hourly rate, the maximum adjusted rate at a 3.5% cap is $191.48 per hour, compared with $194.25 at a 5% cap—a $2.77 hourly difference that compounds over the term.')
para('We have also revised the fuel-surcharge trigger to $4.00 per gallon and the rate to $0.015 per loaded mile for each $0.10 increment above the trigger. At the current DOE on-highway diesel price of approximately $3.72 per gallon, Redrock’s proposed $3.50 trigger would activate upon execution, effectively creating a day-one rate increase rather than protection against an exceptional fuel-price increase. The revised threshold provides a meaningful buffer while retaining an objective, weekly DOE benchmark for loaded miles.')

heading('Section 9 — Indemnification')
para('We cannot accept a one-sided gross-negligence/willful-misconduct carve-out. The counter-turn instead provides a mutual carve-out: neither party receives knock-for-knock protection for losses proximately caused by its own gross negligence or willful misconduct, and the same standard and consequences apply to both parties. Section 9.5 also confirms the parties’ intent that the indemnity obligations be supported by the insurance required under Section 11 and administered consistently with the Texas Oilfield Anti-Indemnity Act, Tex. Civ. Prac. & Rem. Code Chapter 127.')
para('Pinnacle accepts the allocation of subsurface and well-control risk to Company in principle. The Company indemnity is conditioned only to the extent a Contractor Group failure to comply with the Well Control Bridging Document (PBE-WCBD-2024, Revision 3.0) caused or contributed to the event or resulting Losses; a non-causal departure does not eliminate the indemnity. This preserves the agreed operator-risk allocation while maintaining an appropriate incentive to follow the applicable well-control procedures.')

heading('Section 10 — Limitation of Liability')
para('We reject the proposed carve-out for Company’s lost-production and reservoir-damage claims. Those categories remain within the mutual consequential-damages waiver, which applies equally to both parties. As a balanced alternative, the counter-turn excludes both parties’ Section 9 indemnity obligations from both the waiver and the liability cap.')
para('Pinnacle proposes a Contractor aggregate cap equal to the greater of $15,000,000 or two times Contractor’s trailing-twelve-month invoiced amounts under the MSA, measured when the claim first accrues (with amounts annualized if fewer than twelve months have elapsed). This scales the cap to the actual relationship rather than fixing it at $5,000,000 per contract year. The cap does not apply to Section 9 indemnity obligations, insurance proceeds actually recovered, fraud, willful misconduct or criminal conduct, confidentiality breaches, intellectual-property infringement or misappropriation, willful abandonment, or payment obligations for properly performed Services.')

heading('Section 11 — Insurance')
para('The required Contractor’s Pollution Liability limits remain $5,000,000 per occurrence / $10,000,000 aggregate. That level is required for this combination of wellsite construction, flowback, and fluid-hauling work given the exposure associated with fluid handling, transportation, and potential surface releases. The other stated coverage limits remain unchanged.')
para('We accept reciprocal additional-insured status in a limited form: Redrock may be an additional insured on Company’s CGL and umbrella/excess policies solely with respect to liability caused by Company’s sole negligence in performing Services, subject to the applicable policies and endorsements. The status does not extend to Contractor’s acts or omissions, concurrent or contributory negligence, or strict liability.')

heading('Section 14 — Term and Termination')
p14=para('Pinnacle proposes 60 days’ prior written notice for Company’s termination for convenience, a middle ground that allows transition planning while preserving operational flexibility. We cannot accept a Contractor convenience-termination right because continuity is important across active multi-well pad programs. The existing for-cause termination provision, including its 15-day cure period, remains unchanged.')
p14.paragraph_format.keep_with_next=True
para('We reject the proposed early-termination fee. The MSA is non-exclusive and contains no minimum volume or guaranteed revenue commitment, so there is no basis for a payment tied to estimated future revenue that has not been committed. By way of illustration, applying the proposed 25% fee at month 12 to an estimated $18.8 million of remaining-term revenue would produce a $4.7 million charge for work that may never be awarded or performed. The counter-turn therefore retains payment for Services performed through termination but provides no fee for speculative future revenue.')

heading('Sections 28–29 — Governing Law and Dispute Resolution')
para('We accept JAMS as the mediation administrator and propose Houston, Texas as the mediation venue, with a 45-day mediation period. Texas law and exclusive jurisdiction in Midland County, Texas remain unchanged. The counter-turn also restores the mutual jury-trial waiver. A mutual waiver promotes a more predictable and efficient process for both parties in disputes that may involve technical wellsite operations and insurance or indemnity issues.')

p=d.add_paragraph('We hope these revisions provide a constructive basis for the next discussion. We would be pleased to meet with you and Redrock’s commercial team to work through any remaining points and continue toward an agreement that supports both parties’ operational and commercial objectives.')
p.paragraph_format.space_before=Pt(5)
p=d.add_paragraph('Sincerely,')
p.paragraph_format.space_before=Pt(7); p.paragraph_format.space_after=Pt(16)
p=d.add_paragraph(); p.paragraph_format.space_after=Pt(0)
r=p.add_run('Serena Nakamura'); r.bold=True; r.font.color.rgb=RGBColor(24,55,89)
p=d.add_paragraph('Senior Counsel — Commercial & Operations'); p.paragraph_format.space_after=Pt(0)
p=d.add_paragraph('Pinnacle Basin Energy LLC'); p.paragraph_format.space_after=Pt(0)

d.save(out)
print(out)
