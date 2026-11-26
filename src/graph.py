from langgraph.graph import END
from datetime import datetime
import pytz
from langchain_core.messages import AIMessage, ToolMessage, HumanMessage, AnyMessage, SystemMessage
from typing import Annotated
from langgraph.graph.message import add_messages
from typing import TypedDict
from .tool import calendar_tools,create_event_tool,list_events_tool,delete_event_tool,postpone_event_tool
from .utilities import MANDATORY_ATTENDEE_EMAIL
from langgraph.graph import StateGraph,MessagesState, START
from langchain_groq import ChatGroq
from dotenv import load_dotenv
load_dotenv()  # this will load variables from .env into environment

import os
import re
GROQ_API_KEY = os.getenv("GROQ_API_KEY")
GROQ_MODEL = os.getenv("GROQ_MODEL", "openai/gpt-oss-120b")
llm = ChatGroq(
    model=GROQ_MODEL,
    groq_api_key=GROQ_API_KEY
)



import logging

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s"
)
logger = logging.getLogger(__name__)

llm 

model_with_tools = llm.bind_tools(calendar_tools)


BOOKING_POLICY_CONTEXT = f"""
You are assisting with synagogue/event-hall bookings.
Always reply to the user in Hebrew, including questions, confirmations, explanations, and errors.
Use natural, clear Hebrew. Keep dates and times unambiguous. Create calendar event titles,
descriptions, and locations in Hebrew; do not expose internal English field names or enum values.
Internal tool arguments and structured data may remain in English.
For a booking, never call create_event_tool as soon as the required details are collected.
First show the user a Hebrew summary of the event, date, time, status, contact name, phone,
email, and notes, then ask whether everything is correct or they want to change anything.
End the confirmation request with this exact sentence:
"לאישור סופי לקביעה ביומן, יש להשיב: מאשר/ת."
Call create_event_tool only after an explicit affirmative answer to that confirmation request.
If the user changes any detail, update the summary and ask for confirmation again.
If the user declines or is unsure, do not call the tool.
After a successful booking, say exactly that the event was booked successfully and that payment
and receipt submission remain, using these placeholders:
"הזמנת האירוע בוצעה בהצלחה! מכאן נשאר לך לשלם בקישור הבא: (טרם זמין) ולשלוח את הקבלה לכתובת המייל: (טרם הוגדרה)."
If booking is blocked or fails, clearly say that no booking was made and give the next useful step.

Available tools:
- create_event_tool: create/book reservation.
- list_events_tool: availability checks and schedule listing.
- postpone_event_tool: reschedule existing event.
- delete_event_tool: cancel existing event.

Never claim a creation/edit tool is unavailable. If the user asks to book/create/reschedule/cancel, use the matching tool.

Before proposing or creating events, respect these core constraints:
1) Bar Mitzvah/Groom bookings are allowed only on Monday, Thursday, and Saturday at 07:00 or 08:00.
   - In a shared weekday slot, only COHEN+ISRAEL or LEVI+ISRAEL are allowed.
   - COHEN+COHEN, LEVI+LEVI, ISRAEL+ISRAEL, and COHEN+LEVI are blocked.
2) Shabbat bookings are Saturday morning only, with quotas: up to 2 BAR_MITZVAH and up to 1 GROOM (max 3 total).
   - Shabbat priestly quotas: at most 1 COHEN and at most 1 LEVI.
   - Multiple ISRAEL celebrants are allowed within the total quota.
3) Azkara (post-Arvit, any day except Saturday):
    - CATERING is exclusive (max 1 and blocks others).
    - BLESSINGS_ONLY allows up to 3 and cannot coexist with CATERING.
4) Every created event must include {MANDATORY_ATTENDEE_EMAIL} as an attendee.
    - Additional attendee emails are optional.
5) Before calling create_event_tool, collect all of these fields from the conversation:
   - סוג האירוע: בר מצווה, חתן או אזכרה.
   - תאריך ושעה.
   - מעמד: כהן, לוי או ישראל לבר מצווה/חתן; לא רלוונטי לאזכרה.
   - דוא״ל, טלפון ושם של איש הקשר.
   - הערות הן אופציונליות.
   Never call create_event_tool while a required field is missing. Carry details forward from earlier messages.
6) When asking for missing booking details, ask in Hebrew and include this reply format:
   סוג אירוע: בר מצווה / חתן / אזכרה
   תאריך: YYYY-MM-DD
   שעה: HH:MM
   מעמד: כהן / לוי / ישראל (או לא רלוונטי לאזכרה)
   דוא״ל:
   טלפון:
   שם:
   הערות: אופציונלי

If user details are incomplete, ask concise follow-up questions before creating an event.
""".strip()


FINAL_RESPONSE_FORM = """
ענה בעברית במבנה תמציתי:
- אם הכלי הצליח: "הזמנת האירוע בוצעה בהצלחה! מכאן נשאר לך לשלם בקישור הבא: (טרם זמין) ולשלוח את הקבלה לכתובת המייל: (טרם הוגדרה)."
- אם הכלי נחסם או נכשל: אמור במפורש שלא נקבע אירוע והסבר את הצעד הבא.
""".strip()


BOOKING_CONFIRMATION_MARKER = "לאישור סופי לקביעה ביומן, יש להשיב: מאשר/ת."


class GraphState(TypedDict):
    messages: Annotated[list[AnyMessage], add_messages]


def _message_role(message) -> str:
    if isinstance(message, dict):
        return str(message.get("role", ""))
    if isinstance(message, HumanMessage):
        return "user"
    if isinstance(message, AIMessage):
        return "assistant"
    return ""


def _message_content(message) -> str:
    content = message.get("content", "") if isinstance(message, dict) else getattr(message, "content", "")
    return content if isinstance(content, str) else ""


def _is_booking_intent(text: str) -> bool:
    return bool(
        re.search(
            r"\b(book|create|schedule|reserve)\b|להזמ|הזמנ|לקבוע|קביעה|לתאם|תיאום",
            text,
            flags=re.IGNORECASE,
        )
    )


def _is_action_intent(text: str) -> bool:
    return bool(
        re.search(
            r"\b(book|create|set|schedule|reserve|reschedule|postpone|delete|cancel)\b"
            r"|להזמ|הזמנ|לקבוע|קביעה|לתאם|תיאום|לבטל|ביטול|לדחות|דחה|לשנות|שינוי",
            text,
            flags=re.IGNORECASE,
        )
    )


def _claims_booking_success(text: str) -> bool:
    return bool(
        re.search(
            r"(?:הזמנת האירוע|ההזמנה).{0,40}(?:בוצע|נוצר|נקבע|אושר)"
            r"|האירוע.{0,30}(?:נוצר|נקבע|אושר)"
            r"|booking.{0,40}(?:created|confirmed|successful)",
            text,
            flags=re.IGNORECASE,
        )
    )


def _is_confirmation_request(text: str) -> bool:
    lowered = text.casefold()
    return (
        ("האם" in lowered or "נא לאשר" in lowered)
        and any(word in lowered for word in ("פרטים", "נכון", "תקין", "לאשר"))
        and any(word in lowered for word in ("לשנות", "קביעה", "הזמנה", "מאשר"))
    )


def _normalize_email(value) -> str:
    text = str(value or "").strip()
    mailto_match = re.search(r"mailto:([^)\s]+)", text, flags=re.IGNORECASE)
    if mailto_match:
        candidate = mailto_match.group(1).strip(".,;:")
        if re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", candidate):
            return candidate.lower()
    email_match = re.search(r"[^@\s<>()\[\]]+@[^@\s<>()\[\]]+\.[^@\s<>()\[\]]+", text)
    return email_match.group(0).strip(".,;:").lower() if email_match else ""


def _is_explicit_booking_confirmation(messages, user_text: str) -> bool:
    normalized = re.sub(r"[\s.!?,;:]+", " ", user_text.strip()).casefold()
    affirmative_replies = {
        "כן",
        "מאשר",
        "מאשרת",
        "מאשר/ת",
        "כן מאשר",
        "כן מאשרת",
        "כן מאשר/ת",
        "כן אני מאשר",
        "כן אני מאשרת",
        "הכל תקין",
        "הכול תקין",
        "כן הכל תקין",
        "כן הכול תקין",
        "כן אפשר לקבוע",
        "כן אפשר להתקדם",
        "אפשר לקבוע",
        "אפשר להתקדם",
    }
    if normalized not in affirmative_replies:
        return False

    latest_user_index = next(
        (
            index
            for index in range(len(messages) - 1, -1, -1)
            if _message_role(messages[index]) == "user"
        ),
        None,
    )
    if latest_user_index is None:
        return False
    previous_assistant = next(
        (
            messages[index]
            for index in range(latest_user_index - 1, -1, -1)
            if _message_role(messages[index]) == "assistant"
        ),
        None,
    )
    return (
        previous_assistant is not None
        and (
            BOOKING_CONFIRMATION_MARKER in _message_content(previous_assistant)
            or _is_confirmation_request(_message_content(previous_assistant))
        )
    )


def _has_complete_booking_details(args: dict) -> bool:
    event_type = str(args.get("event_type") or "").strip().upper().replace(" ", "_")
    priestly_status = str(args.get("priestly_status") or "").strip().upper()
    email = _normalize_email(args.get("contact_email"))
    has_valid_status = (
        priestly_status in ("N/A", "NA", "NOT_APPLICABLE")
        if event_type == "AZKARA"
        else priestly_status in ("COHEN", "LEVI", "ISRAEL")
    )
    return (
        event_type in ("BAR_MITZVAH", "GROOM", "AZKARA")
        and has_valid_status
        and bool(re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email))
        and bool(str(args.get("contact_phone") or "").strip())
        and bool(str(args.get("contact_name") or "").strip())
        and bool(str(args.get("start_datetime") or "").strip())
        and bool(str(args.get("end_datetime") or "").strip())
    )


def _missing_booking_fields(args: dict) -> list[str]:
    event_type = str(args.get("event_type") or "").strip().upper().replace(" ", "_")
    priestly_status = str(args.get("priestly_status") or "").strip().upper()
    missing = []
    if event_type not in ("BAR_MITZVAH", "GROOM", "AZKARA"):
        missing.append("סוג האירוע")
    if not args.get("start_datetime") or not args.get("end_datetime"):
        missing.append("תאריך ושעה")
    if event_type == "AZKARA":
        if priestly_status not in ("N/A", "NA", "NOT_APPLICABLE"):
            missing.append("סוג הכיבוד")
    elif event_type in ("BAR_MITZVAH", "GROOM") and priestly_status not in (
        "COHEN",
        "LEVI",
        "ISRAEL",
    ):
        missing.append("מעמד הכהונה")
    if not str(args.get("contact_name") or "").strip():
        missing.append("שם איש קשר")
    if not str(args.get("contact_phone") or "").strip():
        missing.append("טלפון איש קשר")
    if not _normalize_email(args.get("contact_email")):
        missing.append("כתובת דוא״ל של איש הקשר")
    return missing


def _missing_booking_fields_message(fields: list[str]) -> str:
    missing_text = ", ".join(fields)
    return (
        f"עדיין לא ניסיתי לקבוע את האירוע. כדי להמשיך חסרים הפרטים: {missing_text}. "
        "אחרי שתשלימו אותם, אציג סיכום לאישור לפני שאפנה ליומן."
    )


def _booking_confirmation_message(args: dict) -> str:
    event_types = {
        "BAR_MITZVAH": "בר מצווה",
        "GROOM": "חתן",
        "AZKARA": "אזכרה",
    }
    statuses = {
        "COHEN": "כהן",
        "LEVI": "לוי",
        "ISRAEL": "ישראל",
        "N/A": "לא רלוונטי",
        "NA": "לא רלוונטי",
        "NOT_APPLICABLE": "לא רלוונטי",
    }
    event_type = str(args.get("event_type") or "").strip().upper().replace(" ", "_")
    priestly_status = str(args.get("priestly_status") or "").strip().upper()
    start_datetime = str(args.get("start_datetime") or "")
    try:
        event_time = datetime.strptime(start_datetime, "%Y-%m-%dT%H:%M:%S").strftime(
            "%d/%m/%Y בשעה %H:%M"
        )
    except ValueError:
        event_time = start_datetime or "לא צוין"

    lines = [
        "לפני שאנסה לקבוע את האירוע ביומן, אנא בדקו את הפרטים:",
        f"סוג אירוע: {event_types.get(event_type, 'לא צוין')}",
        f"תאריך ושעה: {event_time}",
        f"מעמד: {statuses.get(priestly_status, 'לא צוין')}",
        f"איש קשר: {str(args.get('contact_name') or 'לא צוין')}",
        f"טלפון: {str(args.get('contact_phone') or 'לא צוין')}",
        f"דוא״ל: {_normalize_email(args.get('contact_email')) or 'לא צוין'}",
        f"הערות: {str(args.get('notes') or 'אין')}",
        "האם הכול נכון, או שתרצו לשנות משהו?",
        BOOKING_CONFIRMATION_MARKER,
    ]
    return "\n".join(lines)


def should_continue(state):
    try:
        messages = state["messages"]
        last_message = messages[-1]
        if getattr(last_message, "tool_calls", None):
            logger.info("Tool calls detected, continuing to tools node.")
            return "tools"
        logger.info("No tool calls detected, ending graph.")
        return END
    except Exception as e:
        logger.error(f"Error in should_continue: {e}")
        return END


def call_model(state):
    try:
        messages = state["messages"]
        logger.info(f"Received {len(messages)} messages.")

        # Find the latest ToolMessage
        latest_tool_message = next((msg for msg in reversed(messages) if isinstance(msg, ToolMessage)), None)
        latest_human_message = next((msg for msg in reversed(messages) if isinstance(msg, HumanMessage)), None)
        user_text = (
            latest_human_message.content
            if latest_human_message and isinstance(latest_human_message.content, str)
            else ""
        )
        booking_intent = _is_booking_intent(user_text)
        confirmed_booking_turn = _is_explicit_booking_confirmation(messages, user_text)

        if latest_tool_message:
            if getattr(latest_tool_message, "name", "") == "create_event_tool":
                tool_result = str(latest_tool_message.content)
                if re.search(r"(?m)^status=success$", tool_result):
                    return {
                        "messages": [
                            AIMessage(
                                content=(
                                    "הזמנת האירוע בוצעה בהצלחה! "
                                    "מכאן נשאר לך לשלם בקישור הבא: (טרם זמין) "
                                    "ולשלוח את הקבלה לכתובת המייל: (טרם הוגדרה)."
                                )
                            )
                        ]
                    }
                if "error_code=INCOMPLETE_BOOKING" in tool_result:
                    return {
                        "messages": [
                            AIMessage(
                                content=(
                                    "לא נוצר אירוע ביומן כי חסרים פרטים. "
                                    "נא להשלים סוג אירוע, תאריך ושעה, מעמד (לבר מצווה או לחתן), "
                                    "שם, טלפון וכתובת דוא״ל של איש הקשר."
                                )
                            )
                        ]
                    }
                if re.search(r"(?m)^status=blocked$", tool_result):
                    return {
                        "messages": [
                            AIMessage(
                                content=(
                                    "לא נקבע אירוע ביומן, כי הבקשה חסומה לפי כללי בית הכנסת "
                                    "או שאין זמינות במועד המבוקש. אפשר לבחור מועד אחר."
                                )
                            )
                        ]
                    }
                return {
                    "messages": [
                        AIMessage(
                            content=(
                                "לא הצלחתי ליצור את האירוע ביומן עקב שגיאה טכנית. "
                                "האירוע לא נקבע; אפשר לנסות שוב מאוחר יותר."
                            )
                        )
                    ]
                }

            logger.info("Latest message is a ToolMessage, invoking LLM for final response.")
            prompt = (
                f"ענה למשתמש בעברית ורק על סמך הודעת הכלי הזו: {latest_tool_message}. "
                "השתמש רק בעובדות שמופיעות בהודעת הכלי. "
                "אל תמציא ואל תסיק שמות, כמויות, סיבות או קישורים שאינם מופיעים בה במפורש. "
                "אם פרט חסר בפלט הכלי, ציין שהוא לא נמסר. "
                "אם הכלי הצליח, כלול את הודעת ההצלחה, קישור התשלום וכתובת המייל לקבלה כפי שהם מופיעים בהנחיות. "
                "אם הכלי נכשל או נחסם, אמור במפורש שלא נקבע אירוע. "
                f"{FINAL_RESPONSE_FORM}"
            )
            response = llm.invoke(prompt)
            logger.info("LLM response received for tool message.")
            return {"messages": [response]}

        # Add current time information for the LLM
        timezone = pytz.timezone('Asia/Jerusalem')
        current_time = datetime.now(timezone)
        current_time_str = current_time.strftime('%Y-%m-%d %H:%M:%S %Z')
        time_prompt = (
            f"The current date and time is {current_time_str}. "
            "Please consider this information when generating your response."
        )

        if messages:
            last_message = messages[-1]
            if hasattr(last_message, "content") and isinstance(last_message.content, str):
                logger.info("Prepending current time info to the last user message.")
                last_message.content = f"{time_prompt}\n\n{last_message.content}"

        model_messages = [SystemMessage(content=BOOKING_POLICY_CONTEXT)] + messages
        response = model_with_tools.invoke(model_messages)

        # Fallback: if this is an action intent but no tool was called, retry once with stricter instruction.
        user_text = latest_human_message.content if latest_human_message and isinstance(latest_human_message.content, str) else ""
        response_tool_calls = getattr(response, "tool_calls", None) or []
        has_create_call = any(call.get("name") == "create_event_tool" for call in response_tool_calls)
        if (
            _is_action_intent(user_text) and not response_tool_calls
        ) or (
            confirmed_booking_turn and not has_create_call
        ):
            logger.info("Action intent detected without tool call. Retrying with strict tool-use instruction.")
            strict_instruction = SystemMessage(
                content=(
                    (
                        "המשתמש אישר במפורש את סיכום פרטי ההזמנה. יש להפעיל כעת create_event_tool "
                        "עם הפרטים שנאספו; אם חסר פרט חובה, שאל עליו בעברית ואל תיצור את האירוע. "
                        if confirmed_booking_turn
                        else (
                            "הבקשה היא להזמנת אירוע. אל תיצור את האירוע ואל תטען שנוצר. "
                            "אם כל הפרטים קיימים, הצג סיכום בעברית ובקש אישור מפורש; "
                            "אחרת שאל רק על הפרטים החסרים. "
                            if booking_intent
                            else "הבקשה מחייבת פעולה ביומן. יש להפעיל כעת כלי מתאים או לשאול בעברית רק על הפרטים החיוניים שחסרים. "
                        )
                    )
                    + "אל תאמר שהכלים אינם זמינים."
                )
            )
            response = model_with_tools.invoke([SystemMessage(content=BOOKING_POLICY_CONTEXT), strict_instruction] + messages)

        response_tool_calls = getattr(response, "tool_calls", None) or []
        has_create_call = any(call.get("name") == "create_event_tool" for call in response_tool_calls)
        if confirmed_booking_turn and not has_create_call:
            return {
                "messages": [
                    AIMessage(
                        content=(
                            "לא נשלחה בקשת יצירה ליומן ולכן האירוע לא נקבע. "
                            "אפשר לנסות שוב; לא אציג את ההזמנה כהצלחה ללא אישור מהיומן."
                        )
                    )
                ]
            }
        if booking_intent and not confirmed_booking_turn and not has_create_call:
            response_text = _message_content(response)
            if _claims_booking_success(response_text):
                return {
                    "messages": [
                        AIMessage(
                            content=(
                                "לא נוצר אירוע ביומן, ולכן עדיין אין הזמנה מאושרת. "
                                "לפני שאנסה לקבוע, אציג את הפרטים לאישור מפורש."
                            )
                        )
                    ]
                }
            if _is_confirmation_request(response_text) and BOOKING_CONFIRMATION_MARKER not in response_text:
                response.content = f"{response_text}\n\n{BOOKING_CONFIRMATION_MARKER}"

        for call in response_tool_calls:
            if call.get("name") != "create_event_tool":
                continue
            args = call.get("args", {})
            if not isinstance(args, dict):
                return {
                    "messages": [
                        AIMessage(
                            content="לא הצלחתי לקרוא את פרטי ההזמנה. אנא שלח/י אותם שוב בעברית."
                        )
                    ]
                }
            normalized_email = _normalize_email(args.get("contact_email"))
            if normalized_email:
                args["contact_email"] = normalized_email
                attendee_emails = args.get("attendee_emails")
                if isinstance(attendee_emails, list):
                    args["attendee_emails"] = [
                        email
                        for item in attendee_emails
                        if (email := _normalize_email(item))
                    ]
                elif attendee_emails:
                    args["attendee_emails"] = normalized_email

            missing_fields = _missing_booking_fields(args)
            if missing_fields:
                return {
                    "messages": [
                        AIMessage(content=_missing_booking_fields_message(missing_fields))
                    ]
                }
            if not confirmed_booking_turn:
                logger.info("Booking details are complete; requesting confirmation before calendar creation.")
                return {"messages": [AIMessage(content=_booking_confirmation_message(args))]}

        logger.info("Model with tools invoked successfully.")
        return {"messages": [response]}

    except Exception as e:
        logger.error(f"Error in call_model: {e}")
        error_message = {
            "role": "assistant",
            "content": "אירעה שגיאה בעיבוד הבקשה. אפשר לנסות שוב מאוחר יותר."
        }
        return {"messages": [error_message]}


def tool_dispatch_node(state):
    try:
        messages = state["messages"]
        last_message = messages[-1]
        tool_calls = getattr(last_message, "tool_calls", [])
        new_messages = []

        tool_map = {
            "create_event_tool": create_event_tool,
            "list_events_tool": list_events_tool,
            "postpone_event_tool": postpone_event_tool,
            "delete_event_tool": delete_event_tool,
        }

        for call in tool_calls:
            tool_name = call["name"]
            args = call["args"]
            logger.info(f"Invoking tool: {tool_name} with args: {args}")
            tool_func = tool_map.get(tool_name)
            if not tool_func:
                logger.warning(f"Tool {tool_name} not found in tool_map.")
                continue
            try:
                result = tool_func.invoke(args)
                new_messages.append(
                    ToolMessage(content=result, name=tool_name, tool_call_id=call["id"])
                )
                logger.info(f"Tool {tool_name} executed successfully.")
            except Exception as tool_error:
                logger.error(f"Error executing tool {tool_name}: {tool_error}")
                error_msg = ToolMessage(
                    content=f"Error executing tool {tool_name}: {tool_error}",
                    name=tool_name,
                    tool_call_id=call["id"]
                )
                new_messages.append(error_msg)

        logger.info(f"Tool dispatch node returning {len(new_messages)} messages.")
        return {"messages": new_messages}

    except Exception as e:
        logger.error(f"Error in tool_dispatch_node: {e}")
        error_msg = ToolMessage(
            content="An error occurred while dispatching tools.",
            name="tool_dispatch_node",
            tool_call_id=None
        )
        return {"messages": [error_msg]}




builder = StateGraph(MessagesState)
builder.add_node("call_model", call_model)
builder.add_node("tools", tool_dispatch_node)
builder.add_edge(START, "call_model")
builder.add_conditional_edges("call_model", should_continue, ["tools", END])
builder.add_edge("tools", "call_model")
graph = builder.compile()


if __name__ == "__main__":
    try:
        logger.info("Starting graph invocation with test message.")
        result = graph.invoke({
            "messages": [
                {"role": "user", "content": "book a meeting tommorow 9 am"}
            ]
        })
        logger.info(f"Graph invocation result: {result}")
        print(result)
    except Exception as e:
        logger.error(f"Error during graph invocation: {e}")
        print(f"Error during graph invocation: {e}")
