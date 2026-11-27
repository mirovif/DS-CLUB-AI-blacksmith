"""Translate Ollama structured choices into the existing agent tool protocol."""
import json
from dataclasses import replace

from .explanations import ChatCompletions, allowed_templates


WHY_REQUEST = {"intent": "why", "offer_key": "selected"}


def _object_schema(properties):
    return {"type": "object", "required": list(properties),
            "additionalProperties": False, "properties": properties}


def _tool_results(messages):
    calls = {}
    results = []
    for message in messages:
        if message["role"] == "assistant":
            calls.update((call["id"], call["function"]["name"]) for call in message.get("tool_calls", ()))
        elif message["role"] == "tool":
            results.append((calls[message["tool_call_id"]], json.loads(message["content"])))
    return results


class OllamaStructuredWhy(ChatCompletions):
    def complete(self, messages, *, tools=None, timeout=None):
        if not tools or len(messages) < 2:
            return super().complete(messages, tools=tools, timeout=timeout)
        try:
            request = json.loads(messages[1]["content"])
        except (KeyError, TypeError, ValueError):
            request = None
        if request != WHY_REQUEST:
            return super().complete(messages, tools=tools, timeout=timeout)

        results = _tool_results(messages)
        checked = any(name == "check_offer" and output["status"] == "ok" for name, output in results)
        evidence = [output["id"] for name, output in results
                    if name == "get_offer_evidence" and output["status"] == "ok"]
        if evidence:
            prompt = "Choose why or why_compact and cite the exact evidence ID returned by the tool."
            schema = _object_schema({
                "template_id": {"enum": allowed_templates("why", ())},
                "evidence_ids": {"type": "array", "minItems": 1, "maxItems": 1,
                                 "items": {"enum": evidence}},
            })
        else:
            next_tool = "get_offer_evidence" if checked else "check_offer"
            prompt = ("Request evidence for the verified selected offer." if checked
                      else "Request a price and availability check for the selected offer.")
            schema = _object_schema({"tool": {"enum": [next_tool]}, "offer_key": {"const": "selected"}})

        provider_messages = [
            {"role": "system", "content": "You are the Softline recommendation agent. Return only schema-compliant JSON."},
            {"role": "user", "content": f"{prompt}\nRequest: {json.dumps(WHY_REQUEST)}\n"
                                        f"Tool results: {json.dumps(results, ensure_ascii=False)}\n/no_think"},
        ]
        reply = super().complete(provider_messages, timeout=timeout, options={
            "reasoning_effort": "none", "temperature": 0.7, "top_p": 0.8, "seed": 42,
            "response_format": {"type": "json_schema", "json_schema": {
                "name": "softline_agent_step", "strict": True, "schema": schema,
            }},
        })
        if reply.status != "ok" or not reply.message or evidence:
            return reply
        try:
            proposal = json.loads(reply.message["content"])
        except (KeyError, TypeError, ValueError):
            return reply
        if proposal != {"tool": next_tool, "offer_key": "selected"}:
            return reply

        return replace(reply, message={
            "content": None,
            "tool_calls": [{
                "id": f"ollama-{len(results) + 1}",
                "type": "function",
                "function": {"name": proposal["tool"], "arguments": json.dumps({"offer_key": proposal["offer_key"]})},
            }],
        })
