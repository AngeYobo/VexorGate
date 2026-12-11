---------------------------- MODULE VexorGateParallel ----------------------------
(* Parallel calls in VexorGate v0.7.0: atomic check-and-reserve under one gate
   lock, model call outside the lock, finalize under the lock, and the settle
   paths that can land in between.

   Every action below is one critical section of Gate._lock, so each step is
   atomic. The slow model call is the gap between Check and Finalize. That gap
   is only open to other steps in apps that share one Gate across threads: the
   Claude Code hook holds its session lock for the whole check, so there a
   check and its finalize are never interleaved with another call's steps. The
   model allows the extra orderings anyway, which only adds behaviours, so
   what is safe here is also safe for the hook.

   Ground truth: landed[c] says whether the order really exists at the venue.
   The ledger is what the gate believes. The safety question is whether the
   gate can stop counting an order that landed.

   Switches:
     ATOMIC          check and reserve in one critical section (v0.7.0: TRUE)
     SKIP_TENTATIVE  settle-by-ID and observe ignore tentative entries (proposed fix)
     SETTLE_BY_CALL  PostToolUse settles the call's own entry instead of "last" *)
EXTENDS Naturals, FiniteSets

CONSTANTS Calls, Max, None, ATOMIC, SKIP_TENTATIVE, SETTLE_BY_CALL

Counting == {"pending", "ok", "unknown"}

VARIABLES
  phase,   \* init | evaluated | inflight | asked | allowed | blocked | executed
  ok,      \* non-atomic mutant only: result of the evaluation step
  has, tent, st, void,   \* ledger entry per call (dedupe ID = call)
  last,    \* ledger "last": the last finalized non-blocked entry
  landed,  \* ground truth at the venue
  posted   \* PostToolUse already delivered for this call

vars == <<phase, ok, has, tent, st, void, last, landed, posted>>

Counts(c) == has[c] /\ ~void[c] /\ st[c] \in Counting
Others(c) == Cardinality({d \in Calls \ {c} : Counts(d)})

Init ==
  /\ phase = [c \in Calls |-> "init"]
  /\ ok = [c \in Calls |-> FALSE]
  /\ has = [c \in Calls |-> FALSE]
  /\ tent = [c \in Calls |-> FALSE]
  /\ st = [c \in Calls |-> "none"]
  /\ void = [c \in Calls |-> FALSE]
  /\ last = None
  /\ landed = [c \in Calls |-> FALSE]
  /\ posted = [c \in Calls |-> FALSE]

Reserve(c) ==
  /\ has' = [has EXCEPT ![c] = TRUE]
  /\ tent' = [tent EXCEPT ![c] = TRUE]
  /\ st' = [st EXCEPT ![c] = "pending"]
  /\ phase' = [phase EXCEPT ![c] = "inflight"]

\* ledger.record(..., "block"): no entry, and last is cleared
BlockAtCheck(c) ==
  /\ phase' = [phase EXCEPT ![c] = "blocked"]
  /\ last' = None
  /\ UNCHANGED <<has, tent, st>>

\* v0.7.0: rules and reserve in one critical section
Check(c) ==
  /\ ATOMIC /\ phase[c] = "init"
  /\ IF Others(c) < Max THEN Reserve(c) /\ UNCHANGED last ELSE BlockAtCheck(c)
  /\ UNCHANGED <<ok, void, landed, posted>>

\* mutant: the rules run in one section, the reservation in another
Eval(c) ==
  /\ ~ATOMIC /\ phase[c] = "init"
  /\ ok' = [ok EXCEPT ![c] = Others(c) < Max]
  /\ phase' = [phase EXCEPT ![c] = "evaluated"]
  /\ UNCHANGED <<has, tent, st, void, last, landed, posted>>

LateReserve(c) ==
  /\ ~ATOMIC /\ phase[c] = "evaluated"
  /\ IF ok[c] THEN Reserve(c) /\ UNCHANGED last ELSE BlockAtCheck(c)
  /\ UNCHANGED <<ok, void, landed, posted>>

\* ledger.finalize after the model answered (allow, ask or block)
Finalize(c) ==
  /\ phase[c] = "inflight"
  /\ \E d \in {"allow", "ask", "block"} :
       /\ tent' = [tent EXCEPT ![c] = FALSE]
       /\ IF d = "block"
            THEN /\ st' = [st EXCEPT ![c] = "failed"]
                 /\ void' = [void EXCEPT ![c] = TRUE]
                 /\ last' = None
                 /\ phase' = [phase EXCEPT ![c] = "blocked"]
            ELSE /\ UNCHANGED <<st, void>>       \* keeps a status set by evidence
                 /\ last' = c
                 /\ phase' = [phase EXCEPT ![c] = IF d = "allow" THEN "allowed" ELSE "asked"]
  /\ UNCHANGED <<ok, has, landed, posted>>

\* the agent runs an allowed call; the venue decides whether it lands
Execute(c) ==
  /\ phase[c] = "allowed"
  /\ \E l \in BOOLEAN : landed' = [landed EXCEPT ![c] = l]
  /\ phase' = [phase EXCEPT ![c] = "executed"]
  /\ UNCHANGED <<ok, has, tent, st, void, last, posted>>

\* hook PostToolUse: ledger.settle(outcome, tool=...) with no dedupe ID.
\* The outcome is c's own result (or unknown if the response was lost),
\* but it is written to the entry "last" points at.
PostToolUse(c) ==
  /\ phase[c] = "executed" /\ ~posted[c]
  /\ posted' = [posted EXCEPT ![c] = TRUE]
  /\ LET tgt == IF SETTLE_BY_CALL THEN c ELSE last IN
     \E out \in {IF landed[c] THEN "ok" ELSE "failed", "unknown"} :
       IF tgt # None /\ has[tgt]
         THEN st' = [st EXCEPT ![tgt] = out]
         ELSE UNCHANGED st
  /\ UNCHANGED <<phase, ok, has, tent, void, last, landed>>

\* observe(): a status check linked by dedupe ID, honest after execution.
\* Same guard as Ledger.observe: not voided, status pending or unknown.
CanResolve(c) ==
  has[c] /\ ~void[c] /\ st[c] \in {"pending", "unknown"} /\ ~(SKIP_TENTATIVE /\ tent[c])

Observe(c) ==
  /\ phase[c] = "executed" /\ CanResolve(c)
  /\ st' = [st EXCEPT ![c] = IF landed[c] THEN "ok" ELSE "failed"]
  /\ UNCHANGED <<phase, ok, has, tent, void, last, landed, posted>>

\* the contrived case: the venue already reports "cancelled" for an ID
\* the gate has not finalized yet (stale or reused client order ID)
StaleCancel(c) ==
  /\ phase[c] = "inflight" /\ CanResolve(c)
  /\ st' = [st EXCEPT ![c] = "failed"]
  /\ UNCHANGED <<phase, ok, has, tent, void, last, landed, posted>>

Next == \E c \in Calls :
  Check(c) \/ Eval(c) \/ LateReserve(c) \/ Finalize(c) \/ Execute(c)
  \/ PostToolUse(c) \/ Observe(c) \/ StaleCancel(c)

Spec == Init /\ [][Next]_vars

TypeOK ==
  /\ phase \in [Calls -> {"init", "evaluated", "inflight", "asked", "allowed", "blocked", "executed"}]
  /\ st \in [Calls -> {"none", "pending", "ok", "failed", "unknown"}]
  /\ last \in Calls \cup {None}

\* P1: the venue never holds more orders than the limit
P1_Limit == Cardinality({c \in Calls : landed[c]}) <= Max

\* P2: a landed order is never released in the ledger
P2_NoUndercount == \A c \in Calls : landed[c] => Counts(c)

\* P3: an in-flight reservation is never released before finalize
P3_InflightHeld == \A c \in Calls : phase[c] = "inflight" => st[c] \in Counting
==================================================================================
