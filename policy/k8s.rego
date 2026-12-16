package main

import rego.v1

deny contains msg if {
	input.kind == "Deployment"
	not input.spec.template.spec.securityContext.runAsNonRoot
	msg := sprintf("Deployment '%s' must set pod securityContext.runAsNonRoot=true", [input.metadata.name])
}

deny contains msg if {
	input.kind == "Deployment"
	uid := input.spec.template.spec.securityContext.runAsUser
	uid < 10000
	msg := sprintf("Deployment '%s' must set runAsUser >= 10000 (got %d)", [input.metadata.name, uid])
}

deny contains msg if {
	input.kind == "Deployment"
	input.spec.template.spec.automountServiceAccountToken != false
	msg := sprintf("Deployment '%s' must disable automountServiceAccountToken", [input.metadata.name])
}

deny contains msg if {
	input.kind == "Deployment"
	some c in input.spec.template.spec.containers
	not c.securityContext.readOnlyRootFilesystem
	msg := sprintf("Container '%s' must set readOnlyRootFilesystem=true", [c.name])
}

deny contains msg if {
	input.kind == "Deployment"
	some c in input.spec.template.spec.containers
	c.securityContext.allowPrivilegeEscalation != false
	msg := sprintf("Container '%s' must set allowPrivilegeEscalation=false", [c.name])
}

deny contains msg if {
	input.kind == "Deployment"
	some c in input.spec.template.spec.containers
	not "ALL" in c.securityContext.capabilities.drop
	msg := sprintf("Container '%s' must drop ALL Linux capabilities", [c.name])
}

deny contains msg if {
	input.kind == "Deployment"
	some c in input.spec.template.spec.containers
	endswith(c.image, ":latest")
	msg := sprintf("Container '%s' must pin an explicit image tag (not :latest)", [c.name])
}

deny contains msg if {
	input.kind == "Deployment"
	some c in input.spec.template.spec.containers
	not c.resources.limits.memory
	msg := sprintf("Container '%s' must define memory resource limits", [c.name])
}

deny contains msg if {
	input.kind == "Deployment"
	some c in input.spec.template.spec.containers
	c.livenessProbe.httpGet.path != "/healthz"
	msg := sprintf("Container '%s' livenessProbe must target /healthz", [c.name])
}

deny contains msg if {
	input.kind == "Deployment"
	some c in input.spec.template.spec.containers
	c.readinessProbe.httpGet.path != "/healthz"
	msg := sprintf("Container '%s' readinessProbe must target /healthz", [c.name])
}

deny contains msg if {
	input.kind == "Service"
	input.spec.type == "LoadBalancer"
	msg := sprintf("Service '%s' must not expose LoadBalancer directly", [input.metadata.name])
}
