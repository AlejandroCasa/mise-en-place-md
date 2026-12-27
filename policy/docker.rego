package main

import rego.v1

# -----------------------------------------------------------------------------
# OPA / Rego Governance Policy for Hardened Production Dockerfile
# Zero-Trust DevSecOps & Container Hardening (L2 Parity Gate)
# -----------------------------------------------------------------------------

# Rule 1: Deny root user declaration
deny contains msg if {
	some instruction in input
	instruction.Cmd == "user"
	some val in instruction.Value
	lower(val) in {"root", "0", "0:0"}
	msg := sprintf("Prohibited root user found in Dockerfile: '%v'", [val])
}

# Rule 2: Require non-root USER instruction in runtime stage
default has_user := false

has_user if {
	some instruction in input
	instruction.Cmd == "user"
}

deny contains msg if {
	is_array(input)
	not has_user
	msg := "Dockerfile must specify a non-privileged USER instruction (UID >= 10001)"
}

# Rule 3: Require native container HEALTHCHECK
default has_healthcheck := false

has_healthcheck if {
	some instruction in input
	instruction.Cmd == "healthcheck"
}

deny contains msg if {
	is_array(input)
	not has_healthcheck
	msg := "Dockerfile must define a native HEALTHCHECK instruction"
}

# Rule 4: Deny mutable ':latest' image tags in FROM instructions
deny contains msg if {
	some instruction in input
	instruction.Cmd == "from"
	some val in instruction.Value
	contains(lower(val), ":latest")
	msg := sprintf("Dockerfile base image must pin an explicit tag instead of ':latest': '%v'", [val])
}

# Rule 5: Deny hardcoded secret literals in ENV or ARG instructions
deny contains msg if {
	some instruction in input
	instruction.Cmd in {"env", "arg"}
	some val in instruction.Value
	contains(val, "=")
	parts := split(val, "=")
	regex.match("(?i)(password|secret|api[_-]?key|token)", parts[0])
	count(parts) > 1
	trim_space(parts[1]) != ""
	msg := sprintf("Potential hardcoded secret in Dockerfile %s: '%s'", [upper(instruction.Cmd), parts[0]])
}
