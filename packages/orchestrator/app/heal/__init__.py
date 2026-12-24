"""
Pulse Heal — turns an incident that Guard saved into a tested code fix.

Guard gets the app running again; this part repairs the bug. It works on a copy
of the exact code that crashed and leaves the owner's files alone. The fix goes
to a new local branch, which nobody but the owner pushes or merges.
"""
