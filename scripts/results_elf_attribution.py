"""Read ELF identities, sections, exact function bytes and linking metadata."""
import hashlib
import os
from pathlib import Path
import sys

for vendor in (Path(os.environ.get('RESULTS_ELF_VENDOR','/results-replay/vendor')),
               Path(__file__).parent/'.tools/elf-analysis/vendor'):
    if vendor.is_dir():
        sys.path.insert(0, str(vendor))

from elftools.elf.elffile import ELFFile
from elftools.elf.relocation import RelocationSection
from elftools.elf.sections import SymbolTableSection


def file_offset(segments, address, size=1):
    for segment in segments:
        if segment['vaddr'] <= address and address+size <= segment['vaddr']+segment['filesz']:
            return segment['offset']+address-segment['vaddr']
    return None


def read_elf(path, full=True):
    with open(path, 'rb') as stream:
        if stream.read(4) != b'\x7fELF':
            return None
        stream.seek(0)
        elf = ELFFile(stream)
        segments = [dict(vaddr=int(s['p_vaddr']),offset=int(s['p_offset']),filesz=int(s['p_filesz']),
                         memsz=int(s['p_memsz']),flags=int(s['p_flags']))
                    for s in elf.iter_segments() if s['p_type']=='PT_LOAD']
        sections = [dict(name=s.name,offset=int(s['sh_offset']),size=int(s['sh_size']),
                         vaddr=int(s['sh_addr']),type=s['sh_type'],flags=int(s['sh_flags']))
                    for s in elf.iter_sections()]
        result = dict(machine=elf['e_machine'],elf_type=elf['e_type'],bits=elf.elfclass,
                      little_endian=elf.little_endian,segments=segments,sections=sections,
                      needed=[],compiler_comments=[],build_id=None,soname=None,
                      symbols=[],relocations=[],dispatch_slots=[])
        for section in elf.iter_sections():
            if section.name=='.comment':
                result['compiler_comments']=[s.decode(errors='replace') for s in section.data().split(b'\0') if s]
            if section.name=='.note.gnu.build-id':
                for note in section.iter_notes():
                    if note['n_type']=='NT_GNU_BUILD_ID':
                        value=note['n_desc'];result['build_id']=value.hex() if isinstance(value,bytes) else str(value)
            if section.name=='.dynamic':
                for tag in section.iter_tags():
                    if tag.entry.d_tag=='DT_NEEDED':result['needed'].append(tag.needed)
                    if tag.entry.d_tag=='DT_SONAME':result['soname']=tag.soname
        seen=set()
        for section in elf.iter_sections():
            if not isinstance(section,SymbolTableSection) or (not full and section.name!='.dynsym'):
                continue
            for symbol in section.iter_symbols():
                name=symbol.name;typ=symbol['st_info']['type'];address=int(symbol['st_value']);size=int(symbol['st_size'])
                vtable=name.startswith(('_ZTV','_ZTC'));typeinfo=name.startswith(('_ZTI','_ZTS'))
                function=typ in ('STT_FUNC','STT_GNU_IFUNC','STT_LOOS')
                if not name or not (function or vtable or typeinfo):continue
                key=(name,address,size,typ)
                if key in seen:continue
                seen.add(key)
                offset=file_offset(segments,address,size) if size else None
                if elf['e_type']=='ET_REL' and isinstance(symbol['st_shndx'],int) and size:
                    owner=elf.get_section(symbol['st_shndx'])
                    if owner['sh_type']!='SHT_NOBITS' and address+size<=owner['sh_size']:
                        offset=int(owner['sh_offset'])+address
                row=dict(name=name,type=typ,vaddr=address,size=size,file_offset=offset,
                         defined=symbol['st_shndx']!='SHN_UNDEF',table=section.name,
                         kind='vtable' if vtable else 'typeinfo' if typeinfo else 'function',body_sha256=None)
                if full and function and row['defined'] and offset is not None and size:
                    stream.seek(offset);data=stream.read(size)
                    if len(data)==size:row['body_sha256']=hashlib.sha256(data).hexdigest()
                if full:result['symbols'].append(row)
                if vtable and row['defined']:
                    # Itanium ABI header precedes candidate virtual-method slots.
                    for index in range(16,min(size,16+32*(elf.elfclass//8)),elf.elfclass//8):
                        result['dispatch_slots'].append(dict(vaddr=address+index,kind='vtable',symbol=name,
                                                             symbol_offset=index))
        for section in elf.iter_sections():
            if not isinstance(section,RelocationSection):continue
            symbols=elf.get_section(section['sh_link'])
            for relocation in section.iter_relocations():
                address=int(relocation['r_offset']);code=int(relocation['r_info_type']);symbol_index=int(relocation['r_info_sym'])
                name=symbols.get_symbol(symbol_index).name if symbol_index and hasattr(symbols,'get_symbol') else ''
                row=dict(section=section.name,vaddr=address,type=code,symbol=name,
                         addend=int(relocation['r_addend']) if relocation.is_RELA() else None,
                         file_offset=file_offset(segments,address,elf.elfclass//8))
                if elf['e_type']=='ET_REL':
                    owner=elf.get_section(section['sh_info'])
                    row['file_offset']=int(owner['sh_offset'])+address if owner['sh_type']!='SHT_NOBITS' else None
                if full:result['relocations'].append(row)
                code_pointer=(code==8 and row['addend'] is not None and
                              any(s['flags']&1 and s['vaddr']<=row['addend']<s['vaddr']+s['memsz'] for s in segments))
                if elf['e_type']!='ET_REL' and elf['e_machine']=='EM_X86_64' and (code in (6,7,37) or code_pointer):
                    row=dict(row,kind={6:'GLOB_DAT',7:'JUMP_SLOT',37:'IRELATIVE',8:'RELATIVE_CODE_POINTER'}[code])
                    result['dispatch_slots'].append(row)
        # Prefer import bindings over optional vtable samples; live sampling is bounded.
        result['dispatch_slots'].sort(key=lambda r:({'GLOB_DAT':0,'JUMP_SLOT':0,'IRELATIVE':0,
                                                   'RELATIVE_CODE_POINTER':1,'vtable':2}[r['kind']],r['vaddr']))
        return result
