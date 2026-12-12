import base64
import json
from typing import TypeVar
from openai import AsyncOpenAI, BadRequestError
from pydantic import BaseModel
from backend.app.config import get_settings
from backend.app.json_schema import strict_json_schema

settings = get_settings()
T = TypeVar("T", bound=BaseModel)



class NIMClient:
    def __init__(self) -> None:
        self.client = AsyncOpenAI(
            base_url=settings.NVIDIA_BASE_URL,
            api_key=settings.NVIDIA_API_KEY,
            # Fail a stalled request instead of the SDK default (600 s, 2 retries)
            timeout=settings.LLM_TIMEOUT_SECONDS,
            max_retries=settings.LLM_MAX_RETRIES,
        )
        self.text_model = settings.NIM_TEXT_MODEL
        self.vision_model = settings.NIM_VISION_MODEL

    async def generate_structured(
        self,
        system_prompt: str,
        user_prompt: str,
        response_model: type[T],
        model: str | None = None,
    ) -> T:
        target_model = model or self.text_model
        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ]
        json_schema_payload = {
            "type": "json_schema",
            "json_schema": {
                "name": response_model.__name__,
                "schema": strict_json_schema(response_model),
                "strict": True,
            },
        }

        try:
            response = await self.client.chat.completions.create(
                model=target_model,
                messages=messages,
                response_format=json_schema_payload,
                temperature=0.0,
            )
        except BadRequestError:
            # Some NIM models support json_schema without strict=True
            json_schema_payload["json_schema"].pop("strict", None)
            response = await self.client.chat.completions.create(
                model=target_model,
                messages=messages,
                response_format=json_schema_payload,
                temperature=0.0,
            )

        content = response.choices[0].message.content or "{}"
        return response_model.model_validate_json(content)

    async def extract_from_images(
        self,
        system_prompt: str,
        user_prompt: str,
        png_pages: list[bytes],
        response_model: type[T],
    ) -> T:
        user_content: list[dict] = [{"type": "text", "text": user_prompt}]
        for img_bytes in png_pages:
            b64 = base64.b64encode(img_bytes).decode("utf-8")
            user_content.append(
                {
                    "type": "image_url",
                    "image_url": {"url": f"data:image/png;base64,{b64}"},
                }
            )

        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_content},
        ]

        # Prefer enforced structured output; fall back to non-strict, then to a
        # schema-in-prompt request for vision models without json_schema support.
        response_format = {
            "type": "json_schema",
            "json_schema": {
                "name": response_model.__name__,
                "schema": strict_json_schema(response_model),
                "strict": True,
            },
        }
        try:
            response = await self.client.chat.completions.create(
                model=self.vision_model,
                messages=messages,
                response_format=response_format,
                temperature=0.0,
            )
        except BadRequestError:
            response_format["json_schema"].pop("strict", None)
            try:
                response = await self.client.chat.completions.create(
                    model=self.vision_model,
                    messages=messages,
                    response_format=response_format,
                    temperature=0.0,
                )
            except BadRequestError:
                messages[0]["content"] = (
                    f"{system_prompt}\n\n"
                    "Return ONLY valid JSON conforming strictly to this JSON Schema:\n"
                    f"{json.dumps(response_model.model_json_schema())}"
                )
                response = await self.client.chat.completions.create(
                    model=self.vision_model,
                    messages=messages,
                    temperature=0.0,
                )

        return response_model.model_validate_json(_strip_code_fence(response.choices[0].message.content))


def _strip_code_fence(content: str | None) -> str:
    raw = (content or "{}").strip()
    if raw.startswith("```"):
        raw = raw.strip("`").strip()
        if raw.lower().startswith("json"):
            raw = raw[4:]
    return raw.strip()


nim_client = NIMClient()