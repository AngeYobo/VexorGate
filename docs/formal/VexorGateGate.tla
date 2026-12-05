--------------------------- MODULE VexorGateGate ---------------------------
(***************************************************************************)
(* First model of the VexorGate v0.6 gate: approvals, dedupe and outcome   *)
(* states. Amendments are out of scope (v0.7); a scope revision is modeled *)
(* only as "revision increments, and may block more calls" (a narrowing).  *)
(*                                                                         *)
(* A Call is an economic action (what the order does) plus the dedupe key  *)
(* it carries. Two calls with the same action and different dedupe keys    *)
(* are two orders at the venue; the same dedupe key is a retry of one.     *)
(*                                                                         *)
(* Invariants checked:                                                     *)
(*   I1 NoAutoSecondWhileUnknown: a call for an action that already has a  *)
(*      call in state "unknown" under another dedupe key never executes    *)
(*      without a human approval.                                          *)
(*   I2 ApprovalBoundToRevision: an approval only enables execution under  *)
(*      the scope revision it was given for.                               *)
(*   I3 ApprovalNeverOverridesBlock: a call blocked by the rules never     *)
(*      executes, approved or not.                                         *)
(* Plus I4 NoUnapprovedOverfill: the venue never applies more orders for   *)
(* an action than limits.splits allows, unless a human approved one.       *)
(***************************************************************************)
EXTENDS Naturals, FiniteSets

CONSTANTS Actions,      \* economic actions, e.g. {"buy10MSFT"}
          Keys,         \* dedupe keys, e.g. {"k1", "k2"}
          Splits,       \* identical orders the scope allows per action (limits.splits)
          MaxRev        \* bound on scope revisions, for TLC

Calls == Actions \X Keys
Act(c) == c[1]
Key(c) == c[2]

Outcomes == {"none", "reserved", "done", "unknown", "released"}

VARIABLES
  rev,        \* current scope revision
  blocked,    \* calls the rules block under the current revision
  outcome,    \* [Calls -> Outcomes]
  approvals,  \* set of [call, rev, used] records
  effects,    \* set of dedupe keys the venue has applied (per action)
  execs       \* history: one record per execution, for the invariants

vars == <<rev, blocked, outcome, approvals, effects, execs>>

-----------------------------------------------------------------------------
(* Gate decision, as VexorGate computes it before execution.              *)

UnknownSibling(c) ==
  \E d \in Calls : Act(d) = Act(c) /\ Key(d) # Key(c) /\ outcome[d] = "unknown"

(* Ledger: reserved, done and unknown count toward the limit; released   *)
(* does not. The call being checked is excluded (a same-key retry is the   *)
(* same action, not a new one).                                            *)
CountOthers(c) ==
  Cardinality({ d \in Calls : Act(d) = Act(c) /\ Key(d) # Key(c)
                              /\ outcome[d] \in {"reserved", "done", "unknown"} })

Decision(c) ==
  IF c \in blocked THEN "block"
  ELSE IF UnknownSibling(c) THEN "ask"
  ELSE IF CountOthers(c) >= Splits THEN "block"
  ELSE "allow"

ValidApproval(c) ==
  { a \in approvals : a.call = c /\ a.rev = rev /\ ~a.used }

-----------------------------------------------------------------------------
Init ==
  /\ rev = 1
  /\ blocked = {}
  /\ outcome = [c \in Calls |-> "none"]
  /\ approvals = {}
  /\ effects = {}
  /\ execs = {}

(* The agent issues call c and the gate lets it through, either because   *)
(* the decision is allow, or because it is ask and a valid approval        *)
(* exists. A block is final.                                               *)
Execute(c) ==
  /\ outcome[c] \in {"none", "unknown", "released"}   \* first try or retry
  /\ LET dec == Decision(c) IN
       \/ /\ dec = "allow"
          /\ approvals' = approvals
          /\ execs' = execs \cup {[call |-> c, rev |-> rev, viaApproval |-> FALSE,
                                   apprRev |-> 0, unknownSibling |-> UnknownSibling(c),
                                   wasBlocked |-> c \in blocked]}
       \/ /\ dec = "ask"
          /\ \E a \in ValidApproval(c) :
               /\ approvals' = (approvals \ {a}) \cup {[a EXCEPT !.used = TRUE]}
               /\ execs' = execs \cup {[call |-> c, rev |-> rev, viaApproval |-> TRUE,
                                        apprRev |-> a.rev, unknownSibling |-> UnknownSibling(c),
                                        wasBlocked |-> c \in blocked]}
  /\ outcome' = [outcome EXCEPT ![c] = "reserved"]
  /\ UNCHANGED <<rev, blocked, effects>>

(* The venue answers, or the answer is lost. The venue applies an order    *)
(* at most once per dedupe key (effects is a set of <<action, key>>).      *)
(* A lost response may or may not have been applied.                       *)
Ack(c)  == /\ outcome[c] = "reserved"
           /\ outcome' = [outcome EXCEPT ![c] = "done"]
           /\ effects' = effects \cup {c}
           /\ UNCHANGED <<rev, blocked, approvals, execs>>
Fail(c) == /\ outcome[c] = "reserved"
           /\ c \notin effects               \* a rejection means not applied
           /\ outcome' = [outcome EXCEPT ![c] = "released"]
           /\ UNCHANGED <<rev, blocked, approvals, effects, execs>>
Lose(c) == /\ outcome[c] = "reserved"
           /\ outcome' = [outcome EXCEPT ![c] = "unknown"]
           /\ \/ effects' = effects \cup {c}   \* applied, answer lost
              \/ effects' = effects             \* never reached the venue
           /\ UNCHANGED <<rev, blocked, approvals, execs>>

(* v0.7 linked evidence: a status check naming the same dedupe key, after  *)
(* the settle window, resolves unknown. Modeled as a nondeterministic      *)
(* resolution that must agree with what the venue actually applied.        *)
Resolve(c) ==
  /\ outcome[c] = "unknown"
  /\ outcome' = [outcome EXCEPT ![c] =
        IF c \in effects THEN "done" ELSE "released"]
  /\ UNCHANGED <<rev, blocked, approvals, effects, execs>>

(* A human approves a call under the current revision. Approving a call   *)
(* the rules block is allowed here on purpose, to check I3.                *)
Approve(c) ==
  /\ approvals' = approvals \cup {[call |-> c, rev |-> rev, used |-> FALSE]}
  /\ UNCHANGED <<rev, blocked, outcome, effects, execs>>

Withdraw(a) ==
  /\ a \in approvals /\ ~a.used
  /\ approvals' = approvals \ {a}
  /\ UNCHANGED <<rev, blocked, outcome, effects, execs>>

(* A new scope revision. Only narrowing is modeled: it may block more     *)
(* calls. Earlier approvals stay in the set but no longer match rev.       *)
Revise ==
  /\ rev < MaxRev
  /\ rev' = rev + 1
  /\ \E more \in SUBSET Calls : blocked' = blocked \cup more
  /\ UNCHANGED <<outcome, approvals, effects, execs>>

Next ==
  \/ \E c \in Calls : Execute(c) \/ Ack(c) \/ Fail(c) \/ Lose(c)
                      \/ Resolve(c) \/ Approve(c)
  \/ \E a \in approvals : Withdraw(a)
  \/ Revise

Spec == Init /\ [][Next]_vars

-----------------------------------------------------------------------------
(* Invariants                                                              *)

TypeOK ==
  /\ rev \in 1..MaxRev
  /\ blocked \subseteq Calls
  /\ outcome \in [Calls -> Outcomes]

I1_NoAutoSecondWhileUnknown ==
  \A e \in execs : e.unknownSibling => e.viaApproval

I2_ApprovalBoundToRevision ==
  \A e \in execs : e.viaApproval => e.apprRev = e.rev

I3_ApprovalNeverOverridesBlock ==
  \A e \in execs : ~e.wasBlocked

(* The economic property behind I1: the venue never applies more distinct  *)
(* orders for an action than the scope allows, unless a human approved one *)
(* of them. Single use of approvals is structural here (Execute marks the  *)
(* approval used, ValidApproval requires ~used), so it is not restated.    *)
I4_NoUnapprovedOverfill ==
  \A act \in Actions :
    Cardinality({ c \in effects : Act(c) = act }) > Splits
      => \E e \in execs : Act(e.call) = act /\ e.viaApproval

=============================================================================
