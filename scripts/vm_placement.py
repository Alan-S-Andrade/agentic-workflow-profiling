memory_guard = 0.10
high_bw_usage_guarge = '10mbps'
global_vm_list[]
fast_tier_vms_currently_served[]
slow_tier_vms_currently_served[]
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
    while (session_serving == True):
        sleep(1) # repeat every second

        if (global_vm_list.contains(incoming_request) == False): # new session
            new_session_placement(incoming_request)
        
        #run peridioc check on the fast tier
        periodic_check_fast_tier_vms()

        # run periodic check on the slow tier
        periodic_check_slow_tier_vms()

        # update everyone's running SLO timings
        update_global_slo_timings()

def update_global_slo_timings():
    while (!global_vm_list.isEmpty()):
        curr_vm = global_vm_list.get()
        curr_vm.running_SLO = curr_vm.curr_vms_end_to_end_run_time_llm_plus_toolside

def isUnderSLO():
    curr_vms_workload_slo = curr_vm.getWorkload_SLO()
    if (curr_vm_workload_slo > curr_vm.running_SLO):
        return True
    return False

def periodic_check_fast_tier_vms():
    # I need to see if instead of migrating sandbox we can run the straggler using the stronger cores instead
    # This should be based on the BANDWIDTH usage of the agent. So we should look into recording bandwidth usage
    # If we keep running on stronger cores but sandbox is on slow tier we might be adding unsustainable overhead
    if (fast_tier_vms_currently_served.contains(user_idle_vms)):
        # proactively demote vms on the fast tier
        fast_tier_vms_currently_served_waiting_on_user[] = fast_tier_vms_currently_served.get(user_idle_vms).sort_by_best_SLO()
        while (slow_tier_capacity < memory_guard):
            if (fast_tier_vms_currently_served_waiting_on_user.head().isUnderSLO()):
                # demote oldest user idle waiting VMs from fast one by one (demote one, promote one)
                place_at_slow_tier(fast_tier_vms_currently_served_waiting_on_user.pop())
    # now what if all we have is VMs waiting on LLM inference, demote those under SLO only if we have some prioritized VMs to promote
    #prioirity here is SEVERELY under SLO for now
    if (fast_tier_vms_currently_served.contains(waiting_on_llm_vms)):
        # LRU sorting within the list
        fast_tier_vms_currently_serverd_waiting_on_llm[] = fast_tier_vms_currently_served.get(waiting_on_llm_vms).sort_by_best_SLO()
        while (slow_tier_capacity < memory_guard):
            if (slow_tier_vms_currently_served.contains(high_priority_terrible_SLO)):
                high_prioirtiy_terrible_SLOs_in_slow_tier[] = slow_tier_vms_currently_served.get(high_prioirity_terrible_SLO).sort_by_worst_SLO()
                #demote one , promote exactly one (1:1)
                place_at_slow_tier(fast_tier_vms_currently_served_waiting_on_llm.pop()) # obviously check if queue is not empty
                place_at_fast_tier(high_priority_terrible_SLOs_in_slow_tier.pop()) # obviously check if queue is not empty
            

def periodic_check_slow_tier_vms():
    if (slow_tier_vms_currently_running.contains_straggler()):
        stragglers_in_slow_tier[] = slow_tier_vms_currently_served.get_straggler_list()
        # start with idle VMs
        if (stragglers_in_slow_tier.contain(idle_vms_waiting_for_user_input)):
            user_idle_vms_to_promote[] = stragglers_in_slow_tier.get(idle_vms_waiting_for_user_input).sort_by_worst_SLO()
            while (!user_idle_vms_to_promote.isEmpty()):
                user_idle_vm_to_promote = user_idle_vms_to_promote[].pop()
                if (user_idle_vm_to_promote.get_historical_bandwidth_usage() > high_bw_usage_guard):
                    # this means bw is too high and it can affect others' and its own SLO from fetching to much so we must promote sandbox entirely
                    promote_vm_to_fast_tier(user_idle_vm_to_promote)
                elif:
                    # keep microVM on slow node but cores from fast tier
                        if (strong_node.cpu_util < 0.90):
                            give_strong_cores_to_vm(user_idle_vm_to_promote)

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
        if (fast_tier_vms_currently_served.contains_user_idle_vm() == True):
            # From those idle, get LRU one. Place new request at Fast tier
            vm_to_demote = fast_tier_vms_currently_served.get_user_idle_vms().sort_by_longest_user_idle_time().get_head()
            demote_vm_to_slow_tier(vm_to_demote)
            place_at_fast_tier(incoming_request)
        else:
            place_at_slow_tier(incoming_request)
            
def give_strong_cores_to_vm(vm_to_strengthen):
    vm_to_strenghten.compute = "strong"

def give_weak_cores_to_vm(vm_to_weaken):
    # keep microVM on fast node but use cores from slow tier
    # check bandwidth usage before to see if we can do this.
    vm_to_strenghten.compute = "weak"

def promote_vm_to_fast_tier(vm_to_promote):
    # check capacity of fast tier AND this VMs priority
    # even if we're at capacity, depending on priority we must demote someone to run this VM on the fast tier.
    if (vm_to_promote.priority == 0):
        # we must to everything to upgrade this vm
        if (fast_node_capacity < memory_guard):
            place_at_fast_tier(vm_to_promote)
        else:
            # since its hight priority we have to demote based on our tiering heuristics:
            if (!fast_tier_vms_currently_served.get_user_idle_vms().isEmpty()):
                # demote the LRU for the fast tier user waiting VMs
                fast_tier_vms_currently_served_and_user_idle = fast_tier_vms_currently_served.get(user_idle_vms).sort_by_longest_user_idle_time().pop()
                demote_vm_to_slow_tier(fast_tier_vms_currently_served_and_user_idle)
                place_at_fast_tier(vm_to_promote)
            elif (!fast_tier_vms_currently_served.get_waiting_on_llm().isEmpty()):
                # since we have no vms waiting on user input, look at second tier: those waiting on LLM inference
                fast_tier_vms_currently_served_and_waiting_on_llm = fast_tier_vms_currenlty_served.get(waiting_on_llm).sort_by_longest_waiting_on_llm_inference().pop()
                demote_vm_to_slow_tier(fst_tier_vms_currently_served_and_waiting_on_llm)
                place_at_fast_tier(vm_to_promote)    
            else:
                # we have only running CPU vms on fast tier -> just give strong cores and compute remotely for now. Mark for high migration priority
                give_strong_cores_to_vm(vm_to_promote)
                vm_to_promote.sandbox_promotion_priority = 0
    elif (vm_to_promote.priority == 1)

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
    fast_tier_vms_currently_served.insert(incoming_request)

def place_at_slow_tier(incoming_request):
    slow_tier_vms_currently_running.insert(incoming_request)

if __name__ == __main__:
    main()