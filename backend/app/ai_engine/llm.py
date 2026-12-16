from langchain_google_genai import ChatGoogleGenerativeAI

from app.core.config import require_gemini_api_key, settings


def get_llm():
    return ChatGoogleGenerativeAI(
        model=settings.LLM_MODEL,
        google_api_key=require_gemini_api_key(),
        temperature=0.2,
    )


def llm_text(result) -> str:
    """The text of an LLM response, whatever shape ``content`` has (doc 21, D8).

    Current Gemini models return ``content`` as a list of parts (text, thinking, …). LangChain
    messages expose ``.text`` (a property) that joins the text parts and drops the rest; other
    objects fall back to string content, then to joining strings and ``{"type": "text"}``
    blocks. ``None`` → ``""``. Never raises.
    """
    try:
        if result is None:
            return ""
        text = getattr(result, "text", None)
        if isinstance(text, str) and not callable(text):
            return text
        content = getattr(result, "content", result)
        if content is None:
            return ""
        if isinstance(content, str):
            return content
        if isinstance(content, (list, tuple)):
            parts: list[str] = []
            for item in content:
                if isinstance(item, str):
                    parts.append(item)
                elif isinstance(item, dict) and item.get("type") == "text" and isinstance(item.get("text"), str):
                    parts.append(item["text"])
            return "".join(parts)
        return ""
    except Exception:
        return ""
