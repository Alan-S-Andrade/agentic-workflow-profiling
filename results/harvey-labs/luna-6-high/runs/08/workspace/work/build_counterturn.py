from docx import Document
from docx.shared import Pt
from docx.oxml import OxmlElement
from docx.text.paragraph import Paragraph
from copy import deepcopy

src='work/redrock-clean.docx'
out='work/redrock-revised.docx'
doc=Document(src)

def find_para(prefix):
    hits=[p for p in doc.paragraphs if p.text.strip().startswith(prefix)]
    if len(hits)!=1:
        raise ValueError(f'{prefix!r}: found {len(hits)}')
    return hits[0]

def set_para(p, text, label=None, label2=None, bold_all=False):
    # Retain paragraph properties/style while replacing runs. Keep section labels conspicuous.
    pPr=p._p.pPr
    for r in list(p.runs):
        p._p.remove(r._r)
    if label is not None:
        r=p.add_run(label)
        r.bold=True
        r=p.add_run(text)
        r.bold=bold_all
    elif label2 is not None:
        r=p.add_run(label2[0]); r.bold=label2[1]
        r=p.add_run(text); r.bold=bold_all
    else:
        r=p.add_run(text); r.bold=bold_all
    return p

def set_label_para(prefix, label, body):
    p=find_para(prefix)
    return set_para(p, body, label=label)

# Section 1 definitions: identify the current HSE bridging document precisely.
p=find_para('"CPI-U" means')
set_para(p, ' means the Consumer Price Index for All Urban Consumers, U.S. City Average, All Items, Series ID CUUR0000SA0 (Not Seasonally Adjusted), as published by the Bureau of Labor Statistics.', label='"CPI-U"')
p=find_para('"Well Control Bridging Document" means')
set_para(p, ' means the Pinnacle Basin Energy Well Control Bridging Document, Document Reference PBE-WCBD-2024, Revision 3.0, as provided by Company to Contractor and incorporated by reference into this Agreement and each applicable Work Order, including the site-specific well-control protocols, safety procedures, roles and responsibilities, communication protocols, emergency shut-in procedures, and blowout contingency plan.', label='"Well Control Bridging Document"')

# Section 7 — payment.
set_label_para('7.2 Payment Terms.', '7.2 Payment Terms.',
    ' Company shall pay all undisputed amounts reflected in a Proper Invoice within thirty-five (35) days after Company\'s receipt of such Proper Invoice ("Net-35"). Payment shall be made by electronic funds transfer (ACH or wire transfer) to the account designated by Contractor. Company\'s payment of an invoice shall not constitute acceptance of the Services described therein or a waiver of any right or claim Company may have with respect to such Services.')
set_label_para('7.3 Right to Offset.', '7.3 Right to Offset.',
    ' Company may, at any time and upon not less than ten (10) business days\' prior written notice to Contractor identifying the basis for the proposed offset and the specific amounts at issue, offset, deduct, or withhold from any amounts otherwise payable to Contractor under this Agreement any sums that Contractor owes to Company under this Agreement or under any other agreement, contract, or arrangement between the Parties or their Affiliates, including without limitation amounts arising from:')
# Add the per-invoice holdback protection to the existing closing sentence of 7.3.
p=find_para('Company shall provide Contractor with a written statement explaining the basis for any offset')
set_para(p, 'Company shall provide Contractor with a written statement explaining the basis for any offset, deduction, or withholding promptly following the exercise of such right, but the failure to provide such statement shall not affect the validity of Company\'s exercise of its offset right. With respect to any invoice containing a bona fide dispute, Company may withhold up to one hundred fifty percent (150%) of the bona fide disputed amount on that invoice until the dispute is resolved; Company shall timely pay all undisputed amounts in accordance with Section 7.2. This per-invoice limitation does not limit Company\'s separate right to offset amounts otherwise owed by Contractor under this Agreement or any other agreement.')
p=find_para('7.4 Invoice Disputes.')
t=p.text[len('7.4 Invoice Disputes.'):].replace('Net-30 schedule', 'Net-35 schedule')
set_para(p, t, label='7.4 Invoice Disputes.')
set_label_para('7.6 Late-Payment Interest.', '7.6 Late-Payment Interest.',
    ' Any undisputed amount not paid when due under this Section 7 shall bear interest from the due date until paid at a rate equal to the lesser of one percent (1.0%) per month (12% per annum) or the maximum rate permitted under applicable law, including Texas Finance Code §302.001. Interest shall accrue without the requirement of notice or demand. Notwithstanding the foregoing, in no event shall interest charged under this Section exceed the maximum rate permitted under Texas Finance Code §302.001 or other applicable law. If any interest charged hereunder is determined to exceed the maximum lawful rate, such interest shall be automatically reduced to the maximum lawful rate, and any excess interest previously collected shall be applied to outstanding principal or, if no principal is outstanding, refunded to Company.')

# Section 8 — fixed-rate period, CPI-U and fuel surcharge.
set_label_para('8.1 Fixed Rates.', '8.1 Fixed Rates.',
    ' Contractor shall perform all Services at the Rates set forth in Exhibit B. The Rates are firm and fixed through December 31, 2026. The Rates set forth in Exhibit B reflect all costs and expenses to be incurred by Contractor in the performance of Services, including without limitation labor costs, equipment costs, fuel costs, maintenance costs, insurance costs, overhead, profit, and all other costs and expenses of any kind or nature, except for applicable sales, use, and excise taxes as provided in Section 8.4.')
set_label_para('8.2 Annual CPI-U Rate Adjustment.', '8.2 Annual CPI-U Rate Adjustment.',
    ' Effective January 1, 2027, and on each January 1 thereafter during the term of this Agreement, the Rates set forth in Exhibit B shall be adjusted upward by the lesser of: (a) the percentage change in the CPI-U for the twelve-month period ending October 31 of the immediately preceding calendar year; or (b) three and one-half percent (3.5%). The first adjustment shall be effective January 1, 2027, and no CPI-U adjustment shall apply before that date. Rate adjustments are cumulative and compound year over year. For illustrative purposes only, at a blended hourly rate of $185.00 per hour, a 3.5% cap would yield a maximum adjusted rate of $191.48 per hour ($185.00 × 1.035). In the event of a Renewal Term, the CPI-U adjustment mechanism set forth in this Section 8.2 shall continue to apply during each Renewal Term.')
set_label_para('8.3 Fuel Surcharge.', '8.3 Fuel Surcharge.',
    ' In addition to the applicable Rates, Contractor shall be entitled to a fuel surcharge for fluid hauling and mobilization/demobilization services involving Contractor-owned or Contractor-operated vehicles whenever the DOE Diesel Price exceeds $4.00 per gallon (the "Fuel Surcharge Trigger"). The Diesel Baseline is $3.20 per gallon as of April 14, 2025. The surcharge rate shall be $0.015 per loaded mile for each $0.10 per gallon increment (or portion thereof) by which the weekly DOE Diesel Price exceeds the Fuel Surcharge Trigger. The fuel surcharge shall be calculated weekly based on the most recently published DOE Diesel Price as of the Monday preceding the week in which the Services are performed and applied to applicable invoices for the following week. Each invoice claiming a fuel surcharge shall identify the DOE publication date and price used in the calculation. No surcharge shall apply when the DOE Diesel Price is at or below $4.00 per gallon.')

# Section 9 — mutual KFK carveout, statutory support, and well-control condition.
p=find_para('THE INDEMNITY OBLIGATIONS SET FORTH IN THIS SECTION 9.1')
set_para(p, 'THE INDEMNITY OBLIGATIONS SET FORTH IN THIS SECTION 9.1 APPLY WITHOUT LIMITATION AS TO CAUSE AND WITHOUT REGARD TO THE DEGREE OF FAULT OR NEGLIGENCE OF ANY MEMBER OF THE COMPANY GROUP, SUBJECT TO THE MUTUAL GROSS NEGLIGENCE/WILLFUL MISCONDUCT CARVE-OUT SET FORTH IN SECTION 9.1(c).', bold_all=False)
p=find_para('(c) Gross Negligence/Willful Misconduct Carve-Out.')
set_para(p,
    ' NOTWITHSTANDING SECTIONS 9.1(a)-(b), Contractor\'s indemnity obligations under Section 9.1 shall not apply to the extent Losses are proximately caused by the gross negligence or willful misconduct of any member of the Company Group; to that same extent, Company shall defend, indemnify, and hold harmless the Contractor Group from and against such Losses. Notwithstanding Sections 9.2(a)-(b), Company\'s indemnity obligations under Section 9.2 shall not apply to the extent Losses are proximately caused by the gross negligence or willful misconduct of any member of the Contractor Group; to that same extent, Contractor shall defend, indemnify, and hold harmless the Company Group from and against such Losses. This carve-out applies mutually and on the same terms to both Parties and is limited to gross negligence or willful misconduct that is the proximate cause of the applicable Losses.', label2=('(c) ', False))
# Rebuild the subsection with the original bold caption and plain-text clause body.
p=[x for x in doc.paragraphs if 'Contractor\'s indemnity obligations under Section 9.1 shall not apply' in x.text][0]
body=p.runs[-1].text
for r in list(p.runs): p._p.remove(r._r)
r=p.add_run('(c) ')
r=p.add_run('Gross Negligence/Willful Misconduct Carve-Out.'); r.bold=True
p.add_run(body)
# Update reciprocal section 9.2 absolute statement to be expressly subject to the mutual carve-out.
p=find_para('THE INDEMNITY OBLIGATIONS SET FORTH IN THIS SECTION 9.2')
set_para(p, 'THE INDEMNITY OBLIGATIONS SET FORTH IN THIS SECTION 9.2 APPLY WITHOUT LIMITATION AS TO CAUSE AND WITHOUT REGARD TO THE DEGREE OF FAULT OR NEGLIGENCE OF ANY MEMBER OF THE CONTRACTOR GROUP, SUBJECT TO THE MUTUAL GROSS NEGLIGENCE/WILLFUL MISCONDUCT CARVE-OUT SET FORTH IN SECTION 9.1(c).')
# Recast 9.3(b) so subsurface risk is Company risk, with the negotiated causal-compliance condition.
p=find_para("(b) Company's Pollution Indemnity.")
set_para(p,
    ' Company shall defend, indemnify, and hold harmless the Contractor Group from and against all Losses arising out of or related to pollution or contamination that originates from the well, the wellbore, the reservoir, subsurface formations, Company\'s tanks, Company\'s flowlines, Company\'s gathering systems, or Company\'s equipment (other than equipment in the custody, care, or control of Contractor). Company shall also defend, indemnify, and hold harmless the Contractor Group from and against all Losses arising out of or related to subsurface events, well-control incidents, blowouts, cratering, or uncontrolled flow of hydrocarbons, produced water, drilling fluids, completion fluids, or any other substances from the well or reservoir, regardless of cause, including the negligence (whether sole, joint, concurrent, comparative, active, or passive), strict liability, or fault of any member of the Contractor Group. The foregoing indemnity for Losses arising from a well-control event is subject to the following: Company shall have no obligation to indemnify the Contractor Group under this Section 9.3(b) to the extent the well-control event and resulting Losses are caused or contributed to by Contractor Group\'s failure to comply with the Well Control Bridging Document (PBE-WCBD-2024, Revision 3.0) incorporated by reference into this Agreement and the applicable Work Order. Contractor shall be responsible for Losses only to the extent caused or contributed to by such failure, and a failure that did not cause or contribute to the event or Losses shall not limit Company\'s indemnity obligations. In the event of any conflict between this Section 9.3(b) and the Well Control Bridging Document concerning indemnity allocation, this Section 9.3(b) shall control.', label2=('(b) ', False))
p=[x for x in doc.paragraphs if "The foregoing indemnity for Losses arising from a well-control event is subject to the following" in x.text][0]
body=p.runs[-1].text
for r in list(p.runs): p._p.remove(r._r)
p.add_run('(b) ')
r=p.add_run("Company's Pollution Indemnity."); r.bold=True
p.add_run(body)
# Make the Ch. 127 provision expressly cover the revised symmetric indemnities and supporting coverage.
p=find_para('9.5 Compliance with Texas Oilfield Anti-Indemnity Act.')
set_para(p,
    ' The indemnity obligations set forth in this Section 9 are intended to comply in all respects with the Texas Oilfield Anti-Indemnity Act, Tex. Civ. Prac. & Rem. Code Chapter 127 (the "Act"). The Parties acknowledge that certain indemnity agreements in connection with a well for oil, gas, or water, or a mine for a mineral, are void and unenforceable under the Act unless supported by liability insurance coverage provided by the indemnitor. To the extent any indemnity obligation under this Section 9 would be void or unenforceable under the Act absent supporting insurance, the indemnifying Party shall obtain and maintain, at its sole cost and expense, insurance coverage of a type and in an amount sufficient to render that indemnity obligation enforceable under the Act. The Parties intend that the insurance coverages required by Section 11, including additional-insured coverage where applicable, satisfy the Act\'s insurance requirements with respect to each Party\'s indemnity obligations hereunder, including any indemnity for the negligence of the indemnified Party to the extent permitted by the Act. Each Party shall maintain insurance coverage sufficient to support its respective indemnity obligations as required by the Act. If any provision of this Section 9 is found by a court of competent jurisdiction to violate or be unenforceable under the Act, that provision shall be reformed to the minimum extent necessary to render it enforceable while preserving the Parties\' original intent to the greatest extent possible, and all remaining provisions shall continue in full force and effect.', label='9.5 Compliance with Texas Oilfield Anti-Indemnity Act.')

# Section 10 — remove one-sided consequential-damages carve-out; include indemnity exceptions and properly sized cap.
set_label_para('10.1 Waiver of Consequential Damages.', '10.1 Waiver of Consequential Damages.',
    ' NEITHER PARTY SHALL BE LIABLE TO THE OTHER PARTY FOR ANY CONSEQUENTIAL, INCIDENTAL, INDIRECT, SPECIAL, PUNITIVE, OR EXEMPLARY DAMAGES ARISING OUT OF OR RELATED TO THIS AGREEMENT OR THE PERFORMANCE OR NON-PERFORMANCE OF SERVICES HEREUNDER, INCLUDING BUT NOT LIMITED TO LOSS OF PROFITS, LOSS OF REVENUE, LOSS OF USE, LOSS OF PRODUCTION, LOSS OF OPPORTUNITY, LOSS OF GOODWILL, BUSINESS INTERRUPTION, COST OF CAPITAL, COST OF REPLACEMENT SERVICES, AND RESERVOIR DAMAGE, REGARDLESS OF WHETHER SUCH DAMAGES ARE BASED ON CONTRACT, TORT (INCLUDING NEGLIGENCE AND STRICT LIABILITY), BREACH OF WARRANTY, BREACH OF STATUTORY DUTY, OR ANY OTHER LEGAL OR EQUITABLE THEORY, AND REGARDLESS OF WHETHER SUCH PARTY HAS BEEN ADVISED OF THE POSSIBILITY OF SUCH DAMAGES OR WHETHER SUCH DAMAGES WERE FORESEEABLE. THIS WAIVER IS MUTUAL AND APPLIES TO BOTH PARTIES EQUALLY. NOTWITHSTANDING THE FOREGOING, THIS WAIVER SHALL NOT APPLY TO EITHER PARTY\'S INDEMNITY OBLIGATIONS UNDER SECTION 9.')
set_label_para('10.2 Contractor Aggregate Liability Cap.', '10.2 Contractor Aggregate Liability Cap.',
    ' Notwithstanding any other provision of this Agreement, Contractor\'s total aggregate liability to Company and the Company Group for all claims, Losses, and damages arising out of or related to this Agreement, whether based on contract, tort, strict liability, or any other theory, shall not exceed the greater of (a) Fifteen Million Dollars ($15,000,000) or (b) two (2) times the total amounts invoiced by Contractor under this Agreement during the twelve (12)-month period immediately preceding the date the applicable claim or series of related claims first accrues (the "TTM Invoiced Amounts"). If fewer than twelve (12) months have elapsed since the Effective Date, the TTM Invoiced Amounts shall be annualized based on the total amounts invoiced since the Effective Date. The cap in this Section 10.2 is subject to, and shall not apply to the matters set forth in, Section 10.3.')
p=find_para('10.3 Exceptions.')
set_para(p, ' Notwithstanding anything to the contrary in Sections 10.1 and 10.2: ', label='10.3 Exceptions.')
# Replace original four 10.3 enumerated paragraphs and add the required non-cap exclusions.
old=[p for p in doc.paragraphs if p.text.strip().startswith('(a) obligations arising under Section 9 (Indemnification)')]
assert len(old)==1
p_a=old[0]
set_para(p_a, '(a) Neither the waiver in Section 10.1 nor the cap in Section 10.2 shall apply to either Party\'s indemnity obligations under Section 9.')
# Locate subsequent original exception paragraphs based on text.
p_b=find_para('(b) willful abandonment of Services by Contractor')
p_c=find_para('(c) breach of the confidentiality obligations')
p_d=find_para('(d) obligations to pay Rates')
set_para(p_b, '(b) The cap in Section 10.2 shall not apply to amounts actually recovered by Company or the Company Group under insurance policies maintained pursuant to Section 11, and such amounts shall not count toward the cap.')
set_para(p_c, '(c) The cap in Section 10.2 shall not apply to any Losses arising from or related to fraud, willful misconduct, or criminal conduct by Contractor or any member of the Contractor Group.')
set_para(p_d, '(d) The cap in Section 10.2 shall not apply to any Losses arising from breach of the confidentiality obligations set forth in Section 13 or infringement or misappropriation of intellectual-property rights under Section 22.')
# Insert remaining exceptions before Section 11.
sec11=find_para('SECTION 11 — INSURANCE')
for txt in [
    '(e) The cap in Section 10.2 shall not apply to willful abandonment of Services by Contractor without cause or justification.',
    '(f) The cap in Section 10.2 shall not apply to obligations to pay Rates for Services properly performed and accepted in accordance with this Agreement.'
]:
    newp=sec11.insert_paragraph_before(txt)
    newp.style=p_d.style

# Section 11 — correct CPL and reciprocal AI limited to Company's sole negligence.
for ti,ri in [(0,6),(7,6)]:
    cell=doc.tables[ti].cell(ri,1 if ti==0 else 2)
    cell.text='$5,000,000 per occurrence / $10,000,000 aggregate'
# Main section 11.2 reciprocal AI paragraph.
p=find_para('Company shall name Redrock Wellsite Services Inc.')
set_para(p,
    'Company shall name Redrock Wellsite Services Inc. and its Affiliates, directors, officers, and employees as additional insureds under Company\'s Commercial General Liability and Umbrella/Excess Liability policies, solely with respect to liability caused by Company\'s sole negligence in performing Services under this Agreement. Such additional-insured status shall not extend to liability caused by any act or omission of Contractor or any member of the Contractor Group, including concurrent negligence, contributory negligence, or strict liability, and shall be subject to the terms, conditions, and limits of the applicable policies and endorsements.')
# Exhibit C endorsement summary: make the reciprocal status consistent with the MSA and remove broader insurance requests.
p=find_para('(f) Reciprocal Additional Insured.')
set_para(p,
    'Company shall name Redrock Wellsite Services Inc. and its Affiliates, directors, officers, and employees as additional insureds under Company\'s Commercial General Liability and Umbrella/Excess Liability policies solely with respect to liability caused by Company\'s sole negligence in performing Services under the MSA. Such status shall not extend to Contractor Group acts or omissions, concurrent or contributory negligence, or strict liability, and is subject to the terms, conditions, and limits of applicable policies and endorsements.')

# Section 14 — 60-day Company notice, no Contractor convenience termination, no fee.
set_label_para('14.3 Termination for Convenience by Company.', '14.3 Termination for Convenience by Company.',
    ' Company may terminate this Agreement, in whole or in part, at any time for any reason or for no reason, with or without cause, upon sixty (60) days\' prior written notice to Contractor. Upon the effective date of such termination, Contractor shall cease performance of all Services (or such portion of Services as specified in Company\'s termination notice) and shall comply with the demobilization and wind-down obligations set forth in Section 14.7. Upon termination under this Section 14.3, Company shall pay Contractor for all Services satisfactorily performed through the effective date of termination, at the applicable Rates, based on Proper Invoices submitted in accordance with Section 7. No early-termination fee, demobilization payment, wind-down payment, cancellation charge, lost-profit payment, or any other form of compensation for lost future revenue, anticipated profits, or opportunity costs shall be due or payable to Contractor in connection with a termination under this Section 14.3.')
set_label_para('14.4 Contractor Convenience Termination.', '14.4 No Contractor Convenience Termination.',
    ' Contractor shall have no right to terminate this Agreement for convenience. Contractor\'s termination rights are limited to termination for cause under Section 14.5 and termination for insolvency under Section 14.6.')

# Sections 28-29 — accept JAMS; Houston; 45 days; preserve Midland County, Texas law; restore jury waiver.
set_label_para('29.2 Mandatory Mediation.', '29.2 Mandatory Mediation.',
    ' If the Parties are unable to resolve a Dispute through negotiation under Section 29.1 within thirty (30) days, either Party may initiate mediation by providing written notice to the other Party. Mediation shall be administered by JAMS in accordance with its then-current Mediation Rules and shall be conducted in Houston, Texas. The Parties shall participate in good faith in the mediation process for a period of not less than forty-five (45) days from the date of the mediation notice (or such shorter period as the Parties may agree). No Party may commence litigation until the mediation period has expired or the mediator has declared an impasse, whichever occurs first; provided that either Party may seek emergency or injunctive relief at any time. The costs of the mediator shall be shared equally by the Parties; each Party shall bear its own attorneys\' fees and expenses in connection with the mediation.')
# Insert a conspicuous mutual jury trial waiver after the unchanged exclusive-jurisdiction clause and before Section 30.
sec30=find_para('SECTION 30 — ENTIRE AGREEMENT')
jury=('29.4 JURY TRIAL WAIVER. EACH PARTY HEREBY IRREVOCABLY AND UNCONDITIONALLY WAIVES, TO THE FULLEST EXTENT PERMITTED BY APPLICABLE LAW, ANY AND ALL RIGHT TO TRIAL BY JURY IN ANY ACTION, SUIT, PROCEEDING, COUNTERCLAIM, CROSS-CLAIM, OR THIRD-PARTY CLAIM ARISING OUT OF OR RELATING TO THIS AGREEMENT, THE SERVICES, THE TRANSACTIONS CONTEMPLATED HEREBY, OR ANY COURSE OF CONDUCT, COURSE OF DEALING, STATEMENTS (WHETHER ORAL OR WRITTEN), OR ACTIONS OF THE PARTIES RELATED HERETO. EACH PARTY CERTIFIES AND ACKNOWLEDGES THAT: (A) NO REPRESENTATIVE OF THE OTHER PARTY HAS REPRESENTED, EXPRESSLY OR OTHERWISE, THAT SUCH OTHER PARTY WOULD NOT SEEK TO ENFORCE THE FOREGOING WAIVER IN THE EVENT OF LITIGATION; (B) EACH PARTY UNDERSTANDS AND HAS CONSIDERED THE IMPLICATIONS OF THIS WAIVER; (C) EACH PARTY MAKES THIS WAIVER VOLUNTARILY; AND (D) EACH PARTY HAS BEEN INDUCED TO ENTER INTO THIS AGREEMENT BY, AMONG OTHER THINGS, THE MUTUAL WAIVERS AND CERTIFICATIONS IN THIS SECTION 29.4.')
newp=sec30.insert_paragraph_before(jury)
newp.style='Normal'
for r in newp.runs: r.bold=True

# Exhibit B rate schedule: make dates/mechanics consistent with Section 8.
p=find_para('B-1. General.')
set_para(p,
    'The Rates set forth in this Exhibit B are applicable during the Initial Term of the MSA (July 1, 2025, through June 30, 2028). All Rates are firm and fixed through December 31, 2026, and thereafter are subject to annual adjustment in accordance with Section 8.2 of the MSA and, for applicable services, the fuel surcharge mechanism set forth in Section 8.3 of the MSA. Adjustments to Rates shall be made only in accordance with the CPI-U adjustment mechanism set forth in Section 8.2 of the MSA or by mutual written amendment executed by both Parties.', label='B-1. General.  ')
p=find_para('All Rates in this Exhibit B are firm and fixed for the')
set_para(p,
    'All Rates in this Exhibit B are firm and fixed through December 31, 2026. Effective January 1, 2027, and on each January 1 thereafter during the term of the MSA, Rates shall be adjusted in accordance with the CPI-U adjustment mechanism set forth in Section 8.2 of the MSA. Additional adjustments to any Rate may be made by mutual written amendment signed by the authorized representatives of both Parties.')

# Save revised clean version for tracked comparison.
doc.save(out)
print(out)
