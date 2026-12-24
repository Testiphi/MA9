"""State machine core shared by the desktop and Android hosts.

``evidence`` reads pages, ``gateway`` sends inputs, ``ledger`` owns starts,
``chart`` runs states, ``recovery`` maps faults to steps and ``campaign`` keeps
a week of jobs going. Nothing here imports MaaFramework.
"""
