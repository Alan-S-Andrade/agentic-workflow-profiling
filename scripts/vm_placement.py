memory_guard = 0.10
global_vm_list[]
fast_tier_vms_currently_running[]
slow_tier_vms_currently_running[]
session_serving = False
tight_SLO_workloads[]
cluster_tools_based_on_some_similarity['pytest', 'search_tools', 'compilation']

swapoff -a

ROOT = Path(__file__).resolve().parents[1]
GUEST = Path(__file__).with_name("results_microvm_guest.py")
LAYOUTS = {
    "DABstep": "*.trace.jsonl",
    "mini-swe-agent": "*.trace.jsonl",
    "harvey-labs": "transcript.jsonl",
    "tau2-bench": "tools.jsonl",
    "EnterpriseOps-Gym": "*.jsonl",
    "terminal-bench": "terminal_commands.jsonl",
}
REQUIREMENTS = {
    "DABstep": "Stateful recorded smolagents interpreter and hash-matched data/context",
    "mini-swe-agent": "Original SWE-bench image, /testbed checkout, and offline HTTP fixtures where needed",
    "harvey-labs": "Lab sandbox, original documents and workspace tools",
    "tau2-bench": "Matching simulator version and seeded task state",
    "EnterpriseOps-Gym": "Original service implementations and seeded per-session databases",
    "terminal-bench": "Task image, persistent terminal and any task-local Compose services",
}
NETWORK = re.compile(r"https?://|\b(?:urlopen|curl|wget|pip install|apt-get|git clone)\b")

def placement(incoming_request):
    while (sessio_serving == True):
        if (globalvm_list.contains(incoming_request) == False): # new session
            new_session_placement(incoming_request)
        
        # fast tier check periodic check
        periodic_check_fast_tier_vm():
            # I need to see if instead of migrating sandbox we can run the straggler using the stronger cores instead
            # This should be based on the BANDWIDTH usage of the agent. So we should look into recording bandwidth usage
            # If we keep running on stronger cores but sandbox is on slow tier we might be adding unsustainable overhead


        # slow tier check periodic check
        periodic_check_slow_tier_vm():
            if (slow_tier_vms_currently_running.contains_straggler()):
                stragglers_in_slow_tier[] = slow_tier_vms_currently_running.get_straggler_list().sort_by_worst_SLO()
                vm_to_promote


def new_session_placement(incoming_request):
    # if we're not at capacity, put every tight SLO sessions on fast
    if (fast_tier.capacity > memory_guard):
        if (tight_SLO_workloads.contains(incoming_request.type)):
            place_at_fast_tier(incoming_request)
        elif (slow_tier_vms_currently_running.contains_straggler() == True): # since we're not at capacity and EVERY NEW SESSION IS AT SLO, check if we need to promote a straggler first, 
            # then if we don't put new request at fast, if we do  promote straggler and put new request at slow tier
            slow_tier_straggler_vm = slow_tier_vms_currently_running.get(slow_tier_vms_currently_running.contains_straggler().get())
            promote(straggler)
            place_at_slow_tier(incoming_request)
    else:
        # at capacity, if incoming is tight SLO, check if we can demote any user-idle. If not, put new request on slow tier
        if (fast_tier_vms_currently_running.contains_user_idle_vm() == True):
            # From those idle, get LRU one. Place new request at Fast tier
            vm_to_demote = fast_tier_vms_currently_running.get_user_idle_vms().sort_by_longest_user_idle_time().get_head()
            demote_vm_to_slow_tier(vm_to_demote)
            place_at_fast_tier(incoming_request)
        else:
            place_at_slow_tier(incoming_request)
            
def give_strong_cores_to_vm(vm_to_strengthen):
    # keep microVM on slow node but cores from fast tier
    # check bandwidth usage before to see if we can do this.
    if (strong_node.cpu_util < 0.90):
        if ()
        vm_to_strenghten.compute = "strong"


def give_weak_cores_to_vm(vm_to_weaken):
    # keep microVM on fast node but use cores from slow tier
    # check bandwidth usage before to see if we can do this.
    vm_to_strenghten.compute = "weak"

def promote_vm_to_fast_tier():

def demote_vm_to_slow_tier():

def swap_vm_to_disk():

def check_fast_tier_vm():
    if (fasts_tier_vms_currently_running.size() != 0):

def check_slow_tier_vm():
    if (slow_tier_vms_currently_running.size() != 0):        

def main():
    session_serving = True
    traces = 
    placement()

def place_at_fast_tier(incoming_request):
    fast_tier_vms_currently_running.insert(incoming_request)

def place_at_slow_tier(incoming_request):
    slow_tier_vms_currently_running.insert(incoming_request)

if __name__ == __main__:
    main()