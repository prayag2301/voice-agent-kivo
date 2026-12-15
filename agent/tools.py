from browser.fields import FIELDS


def tool(name, description, properties=None):
    properties = properties or {}
    return {
        "name": name,
        "description": description,
        "input_schema": {
            "type": "object",
            "properties": properties,
            "required": list(properties),
            "additionalProperties": False,
        },
    }


TOOLS = [
    tool("open_new_lead", "Open the blank Lead form in EspoCRM."),
    tool("set_field", "Fill one user-provided value and verify it on the form.", {
        "field": {"type": "string", "enum": list(FIELDS)},
        "value": {"type": "string"},
    }),
    tool("read_form", "Read the current values from the open form."),
    tool("request_confirmation", "Review the actual form with the user before saving."),
    tool("save", "Save only after the application has received a separate explicit yes to the latest review."),
    tool("cancel", "Discard the new draft without saving when the user explicitly requests it."),
]
