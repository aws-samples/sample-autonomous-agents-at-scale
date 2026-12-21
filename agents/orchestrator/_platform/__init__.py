"""Platform plumbing, isolated from the concept files.

Everything in this package deals with protocol details, response-format quirks,
and session/credential handling. The concept files (skills, skill_runner, gateway,
delegation, model_policy) depend on these helpers but stay free of the plumbing.
"""
