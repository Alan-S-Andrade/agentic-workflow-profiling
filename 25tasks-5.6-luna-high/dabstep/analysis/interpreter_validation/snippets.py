"""Run snippets in smolagents' LocalPythonInterpreter and in CPython; print the ones that differ.
snippets.py [--fixed]  (--fixed: apply baseline/interpreter_fixes.py first)"""
import io, contextlib, sys
from smolagents.local_python_executor import LocalPythonInterpreter
if "--fixed" in sys.argv:
    from fixed_interpreter import FixedPythonInterpreter as LocalPythonInterpreter
from constants import ADDITIONAL_AUTHORIZED_IMPORTS

S = {
"chained_assign": "a = b = [0]\nb.append(1)\nprint(a, b)",
"with_open": "with open('data/context/manual.md') as f:\n    t = f.read()\nprint(len(t) > 0, f.closed)",
"with_two": "with open('data/context/manual.md') as f, open('data/context/payments-readme.md') as g:\n    print(len(f.read())>0, len(g.read())>0)",
"pandas_filter": "import pandas as pd\ndf = pd.DataFrame({'x':[1,2,3],'y':[3,2,1]})\nprint(df[(df.x > 1) & (df.y < 3)].x.tolist())",
"pandas_cmp_cond": "import pandas as pd\ns = pd.Series([1,2])\nm = s == 1\nprint(m.tolist())",
"numpy_eq": "import numpy as np\na = np.array([1,2,3])\nprint((a == 2).tolist(), (a > 1).sum())",
"ifexp": "x = 3\nprint('a' if x > 2 else 'b', 'a' if x > 5 else 'b')",
"call_from_dict": "d = {'f': lambda v: v + 1}\nprint(d['f'](1))",
"kwargs": "def f(a, b=2, **kw):\n    return a, b, kw\nprint(f(1, c=3), f(*[1, 5]), f(**{'a': 0, 'b': 1}))",
"final_in_try": "try:\n    final_answer('x')\nexcept Exception as e:\n    print('caught', type(e).__name__)",
"try_else_finally": "try:\n    x = 1\nexcept ValueError:\n    print('no')\nelse:\n    print('else')\nfinally:\n    print('fin')",
"except_tuple": "try:\n    int('a')\nexcept (TypeError, ValueError) as e:\n    print('ok', type(e).__name__)",
"augassign_sub": "d = {'a': 1}\nd['a'] += 2\nl = [1]\nl += [2]\ns = {1}\ns |= {2}\nprint(d, l, s)",
"dictcomp_if": "print({k: v for k, v in [(1, 2), (3, 4)] if k > 1}, {x for x in [1, 1, 2]})",
"nested_comp": "print([(i, j) for i in range(3) for j in range(i) if j != 1])",
"sorted_key": "d = {'a': 2, 'b': 3, 'c': 2}\nprint(sorted(d.items(), key=lambda kv: (-kv[1], kv[0])))",
"fstring": "x = 3.14159\nprint(f'{x:.2f} {x!r} {\"s\":>4}|')",
"print_sep_end": "print(1, 2, sep=', ', end='!\\n')\nprint('a', 'b')",
"star_unpack": "a, *b = [1, 2, 3]\nprint(a, b)",
"while_continue": "i = 0\nout = []\nwhile i < 5:\n    i += 1\n    if i % 2:\n        continue\n    out.append(i)\nprint(out)",
"while_else": "i = 0\nwhile i < 2:\n    i += 1\nelse:\n    print('while-else')",
"for_else": "for x in [1, 2]:\n    pass\nelse:\n    print('for-else')\nfor x in [1, 2]:\n    break\nelse:\n    print('not printed')",
"closure": "def mk(n):\n    def add(x):\n        return x + n\n    return add\nprint(mk(2)(3))",
"default_mutable": "def f(x, acc=None):\n    acc = acc or []\n    acc.append(x)\n    return acc\nprint(f(1), f(2))",
"raise_catch": "def g():\n    raise ValueError('bad')\ntry:\n    g()\nexcept ValueError as e:\n    print('caught', e)",
"del_item": "d = {'a': 1, 'b': 2}\ndel d['a']\nl = [1, 2, 3]\ndel l[0]\nprint(d, l)",
"class_def": "class C:\n    def __init__(self, v):\n        self.v = v\n    def inc(self):\n        self.v += 1\n        return self.v\nc = C(1)\nprint(c.inc(), c.v)",
"walrus": "if (n := 3) > 2:\n    print(n)",
"isinstance_tuple": "print(isinstance(3, (int, float)), isinstance('a', (int, float)))",
"any_all_gen": "xs = [1, 2, 3]\nprint(any(x > 2 for x in xs), all(x > 0 for x in xs), sum(x for x in xs if x > 1))",
"next_default": "print(next((x for x in [1, 2] if x > 5), None))",
"bool_ops_value": "d = {}\nv = d.get('k') or 'default'\nw = [] and 5\nprint(v, w, 0 or None)",
"not_in_is_not": "print(3 not in [1], None is not None)",
"string_methods": "print('a,b'.split(','), ' x '.strip(), 'ab'.upper(), '%s-%d' % ('a', 2))",
"global_like": "total = 0\nfor x in [1, 2]:\n    total += x\nprint(total)",
"nested_func_continue": "def keep(xs):\n    out = []\n    for x in xs:\n        if x % 2:\n            continue\n        out.append(x)\n    return out\nprint(keep([1, 2, 3, 4]))",
"break_in_while_in_for": "res = []\nfor a in [1, 2]:\n    i = 0\n    while True:\n        i += 1\n        if i > 2:\n            break\n    res.append((a, i))\nprint(res)",
"continue_in_try": "out = []\nfor x in ['1', 'a', '3']:\n    try:\n        v = int(x)\n    except ValueError:\n        continue\n    out.append(v)\nprint(out)",
"continue_in_with": "out = []\nfor p in ['data/context/manual.md']:\n    with open(p) as f:\n        if True:\n            continue\n    out.append(p)\nprint(out)",
"return_in_for_in_func": "def first_even(xs):\n    for x in xs:\n        if x % 2 == 0:\n            return x\n    return None\nprint(first_even([1, 3, 4, 6]))",
"dict_iter_mutation_safe": "d = {'a': 1}\nfor k in list(d):\n    d[k + 'x'] = 2\nprint(d)",
"set_ops": "a = {1, 2}\nb = {2, 3}\nprint(sorted(a | b), sorted(a & b), sorted(a - b), sorted(a ^ b))",
"slicing": "l = list(range(10))\nprint(l[::-2], l[-3:], 'abcdef'[1:4])",
"int_division": "print(7 // 2, -7 // 2, 7 % 3, 2 ** 10, divmod(7, 2))",
"lambda_default": "fs = [lambda x, i=i: x + i for i in range(3)]\nprint([f(10) for f in fs])",
"tuple_swap": "a, b = 1, 2\na, b = b, a\nprint(a, b)",
"nested_unpack_for": "for (a, b), c in [((1, 2), 3)]:\n    print(a, b, c)",
"enumerate_zip": "for i, (a, b) in enumerate(zip('xy', [1, 2])):\n    print(i, a, b)",
"assert_stmt": "try:\n    assert 1 == 2, 'msg'\nexcept AssertionError as e:\n    print('assert', e)",
"json_csv": "import json, csv\nprint(json.dumps({'a': [1, 2]}), len(list(csv.reader(['a,b', '1,2']))))",
"collections": "from collections import Counter, defaultdict\nc = Counter('aab')\nd = defaultdict(list)\nd['k'].append(1)\nprint(c.most_common(1), dict(d))",
"datetime": "from datetime import datetime, timedelta\nprint((datetime(2023, 1, 1) + timedelta(days=31)).month)",
"multi_target_for_dict": "d = {'a': 1, 'b': 2}\nfor k, v in d.items():\n    if v == 1:\n        continue\n    print(k)",
"if_elif_else": "x = 2\nif x == 1:\n    print(1)\nelif x == 2:\n    print(2)\nelse:\n    print(3)",
"compare_chain_mixed": "x = 5\nprint(0 < x <= 5 != 6)",
"unary": "x = 3\nprint(-x, +x, not x, ~x)",
"none_compare": "x = None\nprint(x == None, x is None)",
"try_return_bare": "def f(v):\n    try:\n        return float(v) > 5\n    except:\n        return False\nprint(f('7'), f('x'))",
"try_return_exc": "def f(v):\n    try:\n        return float(v) > 5\n    except Exception:\n        return False\nprint(f('7'), f('x'))",
"try_break": "def f(xs):\n    for x in xs:\n        try:\n            if x > 1:\n                break\n        except Exception:\n            pass\n    return x\nprint(f([1, 2, 3]))",
"try_continue": "out=[]\nfor x in [1,2,3]:\n    try:\n        if x == 2:\n            continue\n    except Exception:\n        pass\n    out.append(x)\nprint(out)",
"try_finally_return": "def g():\n    try:\n        return 1\n    finally:\n        print('fin')\nprint(g())",
"try_return_in_loop": "def first(xs):\n    for x in xs:\n        try:\n            if int(x) > 1:\n                return int(x)\n        except ValueError:\n            continue\n    return None\nprint(first(['a', '1', '5', '7']))",
"except_reraise": "try:\n    try:\n        1/0\n    except ZeroDivisionError:\n        raise ValueError('v')\nexcept ValueError as e:\n    print('outer', e)",
"str_in": "print('ab' in 'cabd', 'z' in {'z': 1})",
}
results = {}
for name, code in S.items():
    interp = LocalPythonInterpreter(ADDITIONAL_AUTHORIZED_IMPORTS, {})
    from utils import read_only_open
    interp.static_tools.update({"open": read_only_open})
    try:
        out, logs, final = interp(code, {})
        smol = logs + (f"<final {out!r}>" if final else "")
    except Exception as e:
        smol = f"<{type(e).__name__}: {str(e)[:120]}>"
    buf = io.StringIO()
    class FinalAnswer(Exception): pass  # what a real final_answer would do: stop the code
    def final_answer(x): raise FinalAnswer(x)
    try:
        with contextlib.redirect_stdout(buf):
            exec(code, {"final_answer": final_answer, "open": read_only_open})
        cpy = buf.getvalue()
    except FinalAnswer as f:
        cpy = buf.getvalue() + f"<final {f.args[0]!r}>"
    except Exception as e:
        cpy = buf.getvalue() + f"<{type(e).__name__}: {str(e)[:120]}>"
    if smol != cpy:
        print(f"DIFF {name:24} smol={smol!r}\n     {'':24} cpy ={cpy!r}")
print("checked", len(S), "snippets")
