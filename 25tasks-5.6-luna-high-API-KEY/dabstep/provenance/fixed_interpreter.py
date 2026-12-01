"""The agent's Python interpreter with smolagents 1.3.0's interface, but evaluating code with smolagents v1.26.0's
evaluator (vendored, unchanged, in smolagents_v1_26_0_executor.py). Enabled by `run.py --fixed-interpreter`.

Why: smolagents 1.3.0's LocalPythonInterpreter, which runs the agent's code in the published baseline, gets ordinary
Python wrong, partly silently. Seen in this baseline's runs: `continue` in a for loop doesn't skip the rest of the
loop body (filters keep everything); `a or b` / `a and b` give True/False instead of an operand; a generator
expression is a list (`next(...)` fails); f-string format specs are ignored (f"{x:.2f}" prints x unrounded); numpy
comparisons collapse to one bool; for/while `else` blocks never run; `final_answer` inside `try/except Exception` is
swallowed; and chained assignment, `defaultdict` indexing, `**kwargs` calls, comprehensions with conditions,
star unpacking, closures and `del` raise errors. Upstream fixed these between 1.3.0 and 1.26.0.

What is kept from 1.3.0 or fixed here, so that only what code computes changes:
- the interface the 1.3.0 CodeAgent uses: constructor (authorized imports, tools), `static_tools`, `custom_tools`,
  `state`, and `__call__(code, variables) -> (output, logs, is_final_answer)`;
- what the agent is shown: printed output cut by 1.3.0's truncate_content at MAX_LEN_OUTPUT (50000);
  an InterpreterError message is the printed output followed by "Code execution failed at line '<statement>' because
  of the following error:\n<error>"; other exceptions (TypeError, ...) propagate unchanged; syntax errors as before;
  a break/continue outside a loop or return outside a function is such an InterpreterError, with Python's
  SyntaxError message (see FixedPythonInterpreter.__call__);
- the same authorized imports (1.3.0's BASE_BUILTIN_MODULES plus the agent's) with 1.3.0's rule that authorizing a
  module also authorizes its submodules. v1.26 checks every module the code reaches (also via attributes, e.g.
  `os.path`, which is the module `posixpath`) and authorizes only what is listed, so it is given each module, its
  submodules ("os.*", ...) and, when os is authorized, posixpath. Without this, `os.path.join`, `from os.path import
  join` and `import numpy.linalg`, which worked in 1.3.0, fail;
- return/break/continue inside `try` with an `except:` / `except Exception:` handler work as in Python (in both
  versions they are caught by such handlers: see below);
- the dunder attribute `__name__` (e.g. `type(x).__name__`, in 66 of the 848 code actions of the earlier runs), which
  v1.26 blocks with all other dunder attributes; the others stay blocked;
- the 10M-operation limit per code action; no execution timeout (v1.26 adds 30 s by default; 1.3.0 has none).
What comes from v1.26.0 with its evaluator: its builtins (BASE_PYTHON_TOOLS, the same names as 1.3.0's; `getattr`
refuses dunder names), its blocking of other dunder attributes and of dangerous modules/functions, a while-loop limit
of 1,000,000 iterations (1.3.0: 1000), and `__name__ == "__main__"` in the state.
`final_answer(x)` ends the code action with x as the answer, as in 1.3.0, but `except Exception` no longer catches it.

Still different from Python in v1.26 (none of these occurs in the 848 code actions of the earlier runs): `print`
ignores sep=/end=; for/while `else` blocks never run; a function with **kwargs called with **dict also gets the named
parameters in kwargs; star unpacking (`a, *b = ...`) and `:=` raise errors.
"""

import ast
from typing import Any, Dict, List, Tuple

import smolagents.local_python_executor as v130
from smolagents.utils import BASE_BUILTIN_MODULES, truncate_content

import smolagents_v1_26_0_executor as v126

NAME = "smolagents 1.3.0 interface, smolagents v1.26.0 evaluator (baseline/fixed_interpreter.py)"


_v126_evaluate_attribute = v126.evaluate_attribute


def _evaluate_attribute(expression, state, static_tools, custom_tools, authorized_imports):
    """v1.26's evaluate_attribute, except that `x.__name__` is allowed (as in 1.3.0)."""
    if expression.attr == "__name__":
        value = v126.evaluate_ast(expression.value, state, static_tools, custom_tools, authorized_imports)
        return value.__name__
    return _v126_evaluate_attribute(expression, state, static_tools, custom_tools, authorized_imports)


v126.evaluate_attribute = _evaluate_attribute  # evaluate_ast looks it up in the module at call time


# return / break / continue are implemented as exceptions, which in v1.26 (and 1.3.0) derive from Exception, so the
# agent's `except:` or `except Exception:` catches them: `try: return float(v) > 5` + `except: return False` always
# returns False, and a break/continue inside such a try is dropped. As BaseException (like FinalAnswerException) they
# pass the interpreter's `try` handling (it catches Exception), as in Python; `finally` blocks still run. The module
# raises and catches them by their module-level names, so rebinding the names is enough.
class BreakException(BaseException):
    pass


class ContinueException(BaseException):
    pass


class ReturnException(BaseException):
    def __init__(self, value):
        self.value = value


# Python's compile-time error for each, when it is outside any loop (break, continue) or function (return).
MISPLACED_JUMPS = {BreakException: "'break' outside loop", ContinueException: "'continue' not properly in loop",
                   ReturnException: "'return' outside function"}


v126.BreakException, v126.ContinueException, v126.ReturnException = BreakException, ContinueException, ReturnException


def authorized_with_submodules(modules) -> List[str]:
    """1.3.0's import rule (a module authorizes its submodules) in v1.26's terms."""
    modules = set(modules)
    return sorted(modules | {f"{m}.*" for m in modules} | ({"posixpath"} if "os" in modules else set()))


class FixedPythonInterpreter:
    """Drop-in replacement for smolagents 1.3.0's LocalPythonInterpreter."""

    def __init__(self, additional_authorized_imports: List[str], tools: Dict):
        self.custom_tools = {}
        self.state = {"__name__": "__main__"}
        self.additional_authorized_imports = additional_authorized_imports
        self.authorized_imports = authorized_with_submodules(set(BASE_BUILTIN_MODULES) | set(additional_authorized_imports))
        self.static_tools = {**tools, **v126.BASE_PYTHON_TOOLS.copy()}
        self.last_print_outputs = ""  # everything the last code action printed, before truncation (for tracing)

    def __call__(self, code_action: str, additional_variables: Dict) -> Tuple[Any, str, bool]:
        self.state.update(additional_variables)
        expression = ast.parse(code_action)  # a SyntaxError goes to the agent as in 1.3.0

        def final_answer(value):
            raise v126.FinalAnswerException(value)

        self.static_tools["final_answer"] = final_answer  # as 1.3.0 does (its tool isn't called either)
        state = self.state
        state["_print_outputs"] = v126.PrintContainer()
        state["_operations_count"] = {"counter": 0}
        printed = lambda: str(state["_print_outputs"])
        result, node = None, None
        try:
            for node in expression.body:
                result = v126.evaluate_ast(node, state, self.static_tools, self.custom_tools, self.authorized_imports)
            is_final_answer = False
        except v126.FinalAnswerException as e:
            result, is_final_answer = e.value, True
        except v126.InterpreterError as e:
            self.last_print_outputs = printed()
            msg = truncate_content(printed(), max_length=v130.MAX_LEN_OUTPUT)
            msg += f"Code execution failed at line '{ast.get_source_segment(code_action, node)}' because of the following error:\n{e}"
            raise v130.InterpreterError(msg)
        except tuple(MISPLACED_JUMPS) as e:
            # break/continue outside a loop or return outside a function. Python rejects these when compiling, but
            # ast.parse doesn't check them, so the code runs until one is reached; as BaseException (above) nothing
            # caught it here, and it ended the agent's whole run (2026-11-29, DABstep task 1716: a reply's Thought
            # quoted an `if ...: continue` snippet, which 1.3.0 joins into the code action). The model gets an error,
            # like any other failure of its code.
            self.last_print_outputs = printed()
            msg = truncate_content(printed(), max_length=v130.MAX_LEN_OUTPUT)
            msg += (f"Code execution failed at line '{ast.get_source_segment(code_action, node)}' because of the "
                    f"following error:\nSyntaxError: {MISPLACED_JUMPS[type(e)]}")
            raise v130.InterpreterError(msg)
        except BaseException:
            self.last_print_outputs = printed()
            raise
        self.last_print_outputs = printed()
        logs = truncate_content(printed(), max_length=v130.MAX_LEN_OUTPUT)
        state["print_outputs"] = logs  # where 1.3.0 keeps it
        return result, logs, is_final_answer


def install():
    """Make every CodeAgent created from now on use FixedPythonInterpreter (smolagents.agents looks the class up by
    name when an agent is created)."""
    import smolagents.agents

    smolagents.agents.LocalPythonInterpreter = FixedPythonInterpreter
