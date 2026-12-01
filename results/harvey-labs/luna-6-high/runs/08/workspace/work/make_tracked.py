from zipfile import ZipFile, ZIP_DEFLATED
from lxml import etree
from difflib import SequenceMatcher
import re, os, shutil, tempfile

BASE='work/redrock-clean.docx'
REVISED='work/redrock-revised.docx'
OUT='output/counter-turn-redline.docx'
AUTHOR='Pinnacle Basin Energy LLC'
DATE='2025-06-13T00:00:00Z'
W='http://schemas.openxmlformats.org/wordprocessingml/2006/main'
XML='http://www.w3.org/XML/1998/namespace'
NS={'w':W}
qn=lambda s: '{%s}%s'%(W,s)


def read_parts(path):
    with ZipFile(path) as z:
        entries={n:z.read(n) for n in z.namelist()}
    root=etree.fromstring(entries['word/document.xml'])
    paras=root.xpath('.//w:body//w:p',namespaces=NS)
    return entries,root,paras

def ptext(p):
    return ''.join(p.xpath('.//w:t/text()',namespaces=NS))

def run_spans(p):
    spans=[]; cursor=0
    # Direct paragraph runs, or runs in hyperlinks if present, in XML order.
    for r in p.xpath('.//w:r',namespaces=NS):
        if r.xpath('ancestor::w:ins|ancestor::w:del',namespaces=NS): continue
        text=''.join(r.xpath('./w:t/text()',namespaces=NS))
        if not text: continue
        spans.append((cursor,cursor+len(text),r))
        cursor += len(text)
    return spans

def clone_rpr(source_run):
    if source_run is None: return None
    rpr=source_run.find(qn('rPr'))
    return deepcopy(rpr) if rpr is not None else None

from copy import deepcopy

def format_run_text(p, text, start_offset, deletion=False, spans=None):
    """Return ordinary w:r nodes preserving run properties from source paragraph."""
    if spans is None: spans=run_spans(p)
    # split output text across the corresponding source runs
    out=[]
    end_offset=start_offset+len(text)
    pos=start_offset
    while pos<end_offset:
        src=None; span_end=end_offset
        for a,b,r in spans:
            if a <= pos < b:
                src=r; span_end=min(span_end,b); break
        if src is None:
            # Paragraphs with text that is not carried in a run are not expected in these edits.
            span_end=end_offset
        piece=text[pos-start_offset:span_end-start_offset]
        rnode=etree.Element(qn('r'))
        rpr=clone_rpr(src)
        if rpr is not None: rnode.append(rpr)
        tnode=etree.SubElement(rnode, qn('delText' if deletion else 't'))
        if piece[:1].isspace() or piece[-1:].isspace() or '  ' in piece:
            tnode.set('{%s}space'%XML,'preserve')
        tnode.text=piece
        out.append(rnode)
        pos=span_end
    return out

def revision_wrapper(kind, text, source_p, start_offset, idnum, spans=None):
    wrapper=etree.Element(qn(kind))
    wrapper.set(qn('id'),str(idnum))
    wrapper.set(qn('author'),AUTHOR)
    wrapper.set(qn('date'),DATE)
    for r in format_run_text(source_p,text,start_offset,deletion=(kind=='del'),spans=spans):
        wrapper.append(r)
    return wrapper

def textdiff(old_p,new_p,id_state):
    old=ptext(old_p); new=ptext(new_p)
    # Word-sized tokens retain readable, localized changes without splitting every space.
    old_tokens=re.findall(r'\s*\S+|\s+',old)
    new_tokens=re.findall(r'\s*\S+|\s+',new)
    sm=SequenceMatcher(a=old_tokens,b=new_tokens,autojunk=False)
    old_spans=run_spans(old_p); new_spans=run_spans(new_p)
    # Coalesce adjacent non-equal operations into a single revision pair.
    raw=sm.get_opcodes(); ops=[]; k=0
    while k<len(raw):
        tag,i1,i2,j1,j2=raw[k]
        if tag=='equal':
            ops.append((tag,i1,i2,j1,j2)); k+=1; continue
        oi1,oj1=i1,j1; oi2,oj2=i2,j2; k+=1
        while k<len(raw) and raw[k][0]!='equal':
            oi2=raw[k][2]; oj2=raw[k][4]; k+=1
        ops.append(('replace',oi1,oi2,oj1,oj2))
    # Keep paragraph properties, but replace all text runs with localized tracked changes.
    ppr=old_p.find(qn('pPr'))
    for child in list(old_p):
        if child is not ppr: old_p.remove(child)
    old_pos=new_pos=0
    for tag,i1,i2,j1,j2 in ops:
        old_piece=''.join(old_tokens[i1:i2]); new_piece=''.join(new_tokens[j1:j2])
        if tag=='equal':
            for r in format_run_text(old_p,old_piece,old_pos,False,spans=old_spans): old_p.append(r)
        else:
            if old_piece:
                id_state[0]+=1; old_p.append(revision_wrapper('del',old_piece,old_p,old_pos,id_state[0],spans=old_spans))
            if new_piece:
                id_state[0]+=1; old_p.append(revision_wrapper('ins',new_piece,new_p,new_pos,id_state[0],spans=new_spans))
        old_pos += len(old_piece); new_pos += len(new_piece)
    return old,new

def insert_tracked_paragraph(new_p,id_state):
    p=deepcopy(new_p)
    ppr=p.find(qn('pPr'))
    runs=[]
    for r in p.xpath('./w:r|./w:hyperlink/w:r',namespaces=NS):
        parent=r.getparent(); parent.remove(r); runs.append(r)
    for child in list(p):
        if child is not ppr and child.tag != qn('ins'):
            p.remove(child)
    id_state[0]+=1
    ins=etree.Element(qn('ins'))
    ins.set(qn('id'),str(id_state[0])); ins.set(qn('author'),AUTHOR); ins.set(qn('date'),DATE)
    for r in runs: ins.append(r)
    p.append(ins)
    return p

def mark_deleted_paragraph(old_p,id_state):
    ppr=old_p.find(qn('pPr'))
    old_text=ptext(old_p)
    for child in list(old_p):
        if child is not ppr: old_p.remove(child)
    id_state[0]+=1
    old_p.append(revision_wrapper('del',old_text,old_p,0,id_state[0]))

base_entries,base_root,old_paras=read_parts(BASE)
rev_entries,rev_root,new_paras=read_parts(REVISED)
old_texts=[ptext(p) for p in old_paras]
new_texts=[ptext(p) for p in new_paras]
sm=SequenceMatcher(a=old_texts,b=new_texts,autojunk=False)
ids=[0]
changes=0; inserted=0; deleted=0
for tag,i1,i2,j1,j2 in sm.get_opcodes():
    if tag=='equal': continue
    changes += 1
    old_n=i2-i1; new_n=j2-j1
    n=min(old_n,new_n)
    for k in range(n):
        old,new=old_paras[i1+k],new_paras[j1+k]
        if ptext(old)!=ptext(new): textdiff(old,new,ids)
    if new_n>old_n:
        anchor=old_paras[i2] if i2<len(old_paras) else None
        for new in new_paras[j1+old_n:j2]:
            ins_p=insert_tracked_paragraph(new,ids)
            if anchor is not None: anchor.addprevious(ins_p)
            else: old_paras[-1].addnext(ins_p)
            inserted += 1
    if old_n>new_n:
        for old in old_paras[i1+new_n:i2]:
            mark_deleted_paragraph(old,ids); deleted += 1

# Ensure Word displays the tracked revision markup and preserve all other package parts.
base_entries['word/document.xml']=etree.tostring(base_root,xml_declaration=True,encoding='UTF-8',standalone=True)
if 'word/settings.xml' in base_entries:
    settings=etree.fromstring(base_entries['word/settings.xml'])
    if not settings.xpath('./w:trackRevisions',namespaces=NS):
        settings.append(etree.Element(qn('trackRevisions')))
    base_entries['word/settings.xml']=etree.tostring(settings,xml_declaration=True,encoding='UTF-8',standalone=True)
os.makedirs(os.path.dirname(OUT),exist_ok=True)
with ZipFile(OUT,'w',ZIP_DEFLATED) as z:
    for name,data in base_entries.items(): z.writestr(name,data)
print('wrote',OUT,'revision ids',ids[0],'changed opcode groups',changes,'inserted paragraphs',inserted,'deleted paragraphs',deleted)
