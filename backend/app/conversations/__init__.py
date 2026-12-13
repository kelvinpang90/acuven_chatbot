"""The handover state of each conversation, kept in `customer_conversation` (CHAT-TASK-031).

`rules` is DESIGN.md section 8.1's state machine as functions that touch no
database; `store` reads and writes the table's top half, applying a rule to the
row it has locked.
"""
