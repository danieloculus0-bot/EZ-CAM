"""Machine-readable discovery for the existing synthetic facing engine."""
import json

_MANIFEST_JSON = "{\n  \"contract\": \"axiom-capability/1\",\n  \"program\": {\n    \"id\": \"ez-cam\",\n    \"name\": \"EZ-CAM\",\n    \"version\": \"0.1.0\"\n  },\n  \"transports\": [\n    {\n      \"kind\": \"python\",\n      \"call\": \"ezcam.facing_challenge_cli.handle_request(request)\",\n      \"note\": \"Python receipt omits CLI ok flag\"\n    },\n    {\n      \"kind\": \"cli\",\n      \"command\": \"python -m ezcam.facing_challenge_cli\",\n      \"stdin\": \"request JSON\",\n      \"stdout\": \"receipt JSON; exit 0 success, 2 error\"\n    },\n    {\n      \"kind\": \"cli\",\n      \"command\": \"python -m ezcam.capabilities\",\n      \"stdout\": \"this manifest\"\n    }\n  ],\n  \"request_envelope\": {\n    \"action\": \"<operation id>\",\n    \"challenge\": \"existing validated synthetic challenge\",\n    \"proposal\": \"required only for evaluate\"\n  },\n  \"units\": {\n    \"length\": \"mm\",\n    \"volume\": \"mm3\",\n    \"feed\": \"mm/min\",\n    \"stepover\": \"ratio\",\n    \"score\": \"dimensionless\"\n  },\n  \"effects\": {\n    \"read\": \"No external or document changes\"\n  },\n  \"operations\": [\n    {\n      \"id\": \"evaluate\",\n      \"summary\": \"Evaluate one synthetic facing option using existing independent evaluator\",\n      \"category\": \"engineering\",\n      \"effect\": \"read\",\n      \"inputs\": {\n        \"challenge\": \"validated challenge object\",\n        \"proposal\": \"option_id; claimed_score ignored\"\n      },\n      \"receipt\": [\n        \"action\",\n        \"result\"\n      ],\n      \"status\": \"experimental\",\n      \"requires\": \"Synthetic challenge only; not production approval\"\n    },\n    {\n      \"id\": \"rank\",\n      \"summary\": \"Rank synthetic facing options using existing evaluator\",\n      \"category\": \"engineering\",\n      \"effect\": \"read\",\n      \"inputs\": {\n        \"challenge\": \"validated challenge object\"\n      },\n      \"receipt\": [\n        \"action\",\n        \"results\"\n      ],\n      \"status\": \"experimental\",\n      \"requires\": \"Synthetic challenge only; not production approval\"\n    }\n  ]\n}"


def manifest():
    return json.loads(_MANIFEST_JSON)


if __name__ == "__main__":
    print(json.dumps(manifest(), sort_keys=True, allow_nan=False))
