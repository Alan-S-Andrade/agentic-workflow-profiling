from collections import deque
from time import monotonic

from results_workload_slo import forecast_session

memory_guard = 0.10
high_bw_usage_guarge = '10mbps'
global_vm_list[]
admission_queue = deque()
fast_tier_vms_currently_served[]
slow_tier_vms_currently_served[]
session_serving = False
tight_SLO_workloads[]
# Load per-workload p90 deadlines in seconds from results_workload_slos.json.
workload_slo_seconds = load_workload_slos()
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
    if incoming_request not in global_vm_list and incoming_request not in admission_queue:
        admission_queue.append(incoming_request)
    while (session_serving == True):
        sleep(1) # repeat every second

        update_global_slo_timings()

        # Retry the oldest queued request. Remove it only after a successful admission.
        if admission_queue and new_session_placement(admission_queue[0]):
            admission_queue.popleft()
        
        #run peridioc check on the fast tier
        periodic_check_fast_tier_vms()

        # run periodic check on the slow tier
        periodic_check_slow_tier_vms()

def update_global_slo_timings():
    for curr_vm in global_vm_list:
        curr_vm.running_SLO = monotonic() - curr_vm.admitted_at_monotonic
        deadline = workload_slo_seconds[curr_vm.workload]
        curr_vm.slo_slack_seconds = deadline - curr_vm.running_SLO
        # Estimates cover only unfinished work, including the unexpired part of an active wait.
        curr_vm.slo_forecast = forecast_session(
            curr_vm.running_SLO, deadline,
            remaining_inference_seconds=curr_vm.estimate_remaining_inference_seconds(),
            remaining_tool_seconds=curr_vm.estimate_remaining_tool_seconds(),
            remaining_user_wait_seconds=curr_vm.estimate_remaining_user_wait_seconds(),
        )

def isUnderSLO(curr_vm):
    return curr_vm.slo_slack_seconds >= 0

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
    stragglers = slow_tier_vms_currently_running.get_user_idle_vms()
    candidates = sorted(
        (resident for resident in stragglers if resident.slo_forecast["predicted_miss"]),
        key=lambda resident: resident.slo_forecast["projected_slack_seconds"],
    )
    for resident in candidates:
        if resident.get_historical_bandwidth_usage() > high_bw_usage_guard:
            promote_vm_to_fast_tier(resident)
        elif strong_node.cpu_util < 0.90:
            give_strong_cores_to_vm(resident)

def new_session_placement(incoming_request):
    if fast_tier.has_room(incoming_request, memory_guard):
        if incoming_request.type not in tight_SLO_workloads and slow_tier.has_room(incoming_request, memory_guard):
            straggler = slow_tier_vms_currently_running.get_straggler()
            # A promotion that only lends fast cores does not make a slow-tier RAM slot available.
            if straggler and promote_vm_to_fast_tier(straggler):
                place_at_slow_tier(incoming_request)
                return True
        place_at_fast_tier(incoming_request)
        return True

    if incoming_request.type in tight_SLO_workloads:
        for resident in fast_tier_vms_currently_served.get_user_idle_vms().sort_by_longest_user_idle_time():
            if (slow_tier.has_room(resident, memory_guard)
                    and fast_tier.has_room_after_removing(resident, incoming_request, memory_guard)
                    and demote_vm_to_slow_tier(resident)):
                place_at_fast_tier(incoming_request)
                return True

    if slow_tier.has_room(incoming_request, memory_guard) or swap_best_running_vm_from_slow_tier_to_disk(incoming_request):
        place_at_slow_tier(incoming_request)
        return True

    # Both tiers are full and no safe spill can make room. Leave the request queued.
    return False
            
def give_strong_cores_to_vm(vm_to_strengthen):
    vm_to_strenghten.compute = "strong"

def swap_best_running_vm_from_slow_tier_to_disk(incoming_request):
    for resident in slow_tier_vms_currently_running.sort_by_most_slo_slack():
        # Skip candidates whose SLO slack cannot cover remaining work and disk spill/restore.
        if (can_spill_without_slo_risk(resident)
                and slow_tier.has_room_after_removing(resident, incoming_request, memory_guard)
                and swap_off_to_disk(resident)):
            return True
    return False

def can_spill_without_slo_risk(resident):
    slack = resident.slo_forecast["projected_slack_seconds"]
    spill_seconds = resident.estimate_spill_and_restore_seconds()
    return slack is not None and spill_seconds is not None and spill_seconds <= slack

def give_weak_cores_to_vm(vm_to_weaken):
    # keep microVM on fast node but use cores from slow tier
    # check bandwidth usage before to see if we can do this.
    vm_to_strenghten.compute = "weak"

def promote_vm_to_fast_tier(vm_to_promote):
    # Return True only after moving the resident's RAM to the fast tier.
    # check capacity of fast tier AND this VMs priority
    # even if we're at capacity, depending on priority we must demote someone to run this VM on the fast tier.
    if (vm_to_promote.priority == 0):
        # we must to everything to upgrade this vm
        if (fast_node_capacity < memory_guard):
            place_at_fast_tier(vm_to_promote)
            return True
        else:
            # since its hight priority we have to demote based on our tiering heuristics:
            if (!fast_tier_vms_currently_served.get_user_idle_vms().isEmpty()):
                # demote the LRU for the fast tier user waiting VMs
                fast_tier_vms_currently_served_and_user_idle = fast_tier_vms_currently_served.get(user_idle_vms).sort_by_longest_user_idle_time().pop()
                demote_vm_to_slow_tier(fast_tier_vms_currently_served_and_user_idle)
                place_at_fast_tier(vm_to_promote)
                return True
            elif (!fast_tier_vms_currently_served.get_waiting_on_llm().isEmpty()):
                # since we have no vms waiting on user input, look at second tier: those waiting on LLM inference
                fast_tier_vms_currently_served_and_waiting_on_llm = fast_tier_vms_currenlty_served.get(waiting_on_llm).sort_by_longest_waiting_on_llm_inference().pop()
                demote_vm_to_slow_tier(fst_tier_vms_currently_served_and_waiting_on_llm)
                place_at_fast_tier(vm_to_promote)
                return True
            else:
                # we have only running CPU vms on fast tier -> just give strong cores and compute remotely for now. Mark for high migration priority
                give_strong_cores_to_vm(vm_to_promote)
                vm_to_promote.sandbox_promotion_priority = 0
                return False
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
    