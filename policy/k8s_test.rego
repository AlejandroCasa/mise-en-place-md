package main

import rego.v1

test_hardened_deployment_passes if {
	res := deny with input as {
		"kind": "Deployment",
		"metadata": {"name": "mise-en-place-md"},
		"spec": {
			"template": {
				"spec": {
					"automountServiceAccountToken": false,
					"securityContext": {"runAsNonRoot": true, "runAsUser": 10001},
					"containers": [
						{
							"name": "mise-en-place-md",
							"image": "mise-en-place-md:1.0.0-rc1",
							"securityContext": {
								"readOnlyRootFilesystem": true,
								"allowPrivilegeEscalation": false,
								"capabilities": {"drop": ["ALL"]},
							},
							"resources": {"limits": {"memory": "512Mi"}},
							"livenessProbe": {"httpGet": {"path": "/healthz"}},
							"readinessProbe": {"httpGet": {"path": "/healthz"}},
						},
					],
				},
			},
		},
	}
	count(res) == 0
}

test_insecure_deployment_rejected if {
	res := deny with input as {
		"kind": "Deployment",
		"metadata": {"name": "bad-app"},
		"spec": {
			"template": {
				"spec": {
					"automountServiceAccountToken": true,
					"securityContext": {"runAsNonRoot": false, "runAsUser": 0},
					"containers": [
						{
							"name": "bad-app",
							"image": "bad-app:latest",
							"securityContext": {
								"readOnlyRootFilesystem": false,
								"allowPrivilegeEscalation": true,
								"capabilities": {"drop": []},
							},
							"resources": {"limits": {}},
							"livenessProbe": {"httpGet": {"path": "/"}},
							"readinessProbe": {"httpGet": {"path": "/"}},
						},
					],
				},
			},
		},
	}
	count(res) >= 9
}

test_loadbalancer_service_rejected if {
	res := deny with input as {
		"kind": "Service",
		"metadata": {"name": "bad-svc"},
		"spec": {"type": "LoadBalancer"},
	}
	count(res) == 1
}
