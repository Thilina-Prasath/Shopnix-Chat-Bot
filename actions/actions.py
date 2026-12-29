import os
import re
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Text

import requests
from dotenv import load_dotenv
from rasa_sdk import Action, Tracker
from rasa_sdk.events import SlotSet
from rasa_sdk.executor import CollectingDispatcher

# Load the shopnix-bot/.env file
load_dotenv(Path(__file__).resolve().parent.parent / ".env")

BACKEND_API_URL = os.getenv("BACKEND_API_URL", "http://127.0.0.1:3000").rstrip("/")
BOT_API_KEY = os.getenv("BOT_API_KEY", "")


def call_backend(
    path: str,
    params: Optional[Dict[str, Any]] = None,
    max_retries: int = 3,
) -> requests.Response:
    if not BOT_API_KEY:
        raise ValueError("BOT_API_KEY is missing in shopnix-bot/.env")

    url = f"{BACKEND_API_URL}{path}"
    headers = {
        "x-bot-api-key": BOT_API_KEY,
        "Connection": "close",
    }
    last_error = None
    last_response = None
    deadline = time.time() + 20.0

    for attempt in range(max_retries):
        remaining = deadline - time.time()
        if attempt > 0 and remaining <= 1.0:
            break
        read_timeout = max(2.0, min(10.0, remaining))
        t0 = time.time()
        try:
            response = requests.get(
                url,
                params=params,
                headers=headers,
                timeout=(5, read_timeout),
            )
            last_response = response
            if response.status_code in (502, 503, 504) and attempt < max_retries - 1:
                wait_sec = 2.0 if response.status_code == 503 else 0.5
                print(
                    f"Backend HTTP {response.status_code} (attempt {attempt + 1}/{max_retries}) "
                    f"for {path} in {time.time() - t0:.2f}s - retrying in {wait_sec}s",
                    flush=True,
                )
                if deadline - time.time() > wait_sec + 1.5:
                    time.sleep(wait_sec)
                    continue
            return response
        except requests.RequestException as err:
            last_error = err
            print(
                f"Backend HTTP error (attempt {attempt + 1}/{max_retries}) "
                f"for {path} after {time.time() - t0:.2f}s: {type(err).__name__}: {err}",
                flush=True,
            )
            if attempt < max_retries - 1 and deadline - time.time() > 2.0:
                time.sleep(0.5)
                continue
            raise

    if last_response is not None:
        return last_response
    raise last_error


def format_price(value: Any) -> str:
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, (int, float)):
        num = float(value)
        return f"{num:,.0f}" if num.is_integer() else f"{num:,.2f}"
    try:
        num = float(str(value).replace(",", "").strip())
        return f"{num:,.0f}" if num.is_integer() else f"{num:,.2f}"
    except (TypeError, ValueError):
        return str(value)


def extract_product_name(text: str) -> Optional[str]:
    if not text:
        return None

    cleaned = text.strip()
    cleaned = re.sub(
        r"^(?:please\s+|can you\s+|tell me\s+|show me\s+)?"
        r"(?:(?:what(?:'s| is)?\s+(?:the\s+)?)?(?:price|cost|rate|details?|info(?:rmation)?)\s+(?:of|for|about)\s+"
        r"|(?:price|cost|rate)\s+"
        r"|how\s+much\s+(?:is|for|does)\s+"
        r"|details?\s+about\s+"
        r"|tell\s+me\s+about\s+"
        r"|do\s+you\s+have\s+)",
        "",
        cleaned,
        flags=re.IGNORECASE,
    )
    cleaned = re.sub(
        r"\s*(?:එකේ\s+(?:මිල|ගාණ|ගැන).*|ගැන\s+විස්තර.*|විස්තර\s+කියන්න.*|මිල\s+කීයද.*|ගාණ\s+කීයද.*|තියෙනවද.*)$",
        "",
        cleaned,
    )
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" ?.!,")

    if len(cleaned) < 2 or re.fullmatch(
        r"(?:what(?:'s| is)?\s+(?:the\s+)?)?(?:price|cost|rate|product|item|details?|info(?:rmation)?)",
        cleaned,
        flags=re.IGNORECASE,
    ):
        return None

    return cleaned


def lookup_product_and_reply(
    dispatcher: CollectingDispatcher,
    product_name: str,
) -> None:
    try:
        resp = call_backend("/api/chat/bot/product", params={"name": product_name})

        if resp.status_code == 404:
            dispatcher.utter_message(
                text=f"Sorry, we could not find a product named '{product_name}' in our store."
            )
        elif resp.ok:
            product = resp.json().get("product", {})
            p_name = product.get("name", product_name)
            price = product.get("price")
            colors = product.get("colors", [])

            if price is not None:
                response_text = (
                    f"According to our system, '{p_name}' "
                    f"is priced at Rs. {format_price(price)}."
                )
            else:
                response_text = (
                    f"According to our system, the price for '{p_name}' "
                    f"is not listed."
                )

            if colors and isinstance(colors, list):
                color_string = ", ".join(map(str, colors))
                response_text += (
                    f" This product is available in the following colors: {color_string}."
                )

            dispatcher.utter_message(text=response_text)
        else:
            print(f"----- PRODUCT API ERROR -----: {resp.status_code} {resp.text}", flush=True)
            dispatcher.utter_message(
                text="An error occurred while fetching product details."
            )

    except Exception as e:
        print(f"----- PRODUCT API ERROR -----: {type(e).__name__}: {e}", flush=True)
        dispatcher.utter_message(
            text="An error occurred while connecting to the store service."
        )


class ActionCheckDatabaseStatus(Action):
    def name(self) -> Text:
        return "action_check_database_status"

    def run(
        self,
        dispatcher: CollectingDispatcher,
        tracker: Tracker,
        domain: Dict[Text, Any],
    ) -> List[Dict[Text, Any]]:
        order_id = tracker.get_slot("order_id")

        if not order_id or not str(order_id).strip():
            dispatcher.utter_message(text="Please provide a valid Order ID.")
            return [SlotSet("order_id", None)]

        order_id = str(order_id).strip()

        try:
            resp = call_backend("/api/chat/bot/order", params={"orderId": order_id})

            if resp.status_code == 404:
                dispatcher.utter_message(
                    text=f"Sorry, we could not find an order matching {order_id} in our system."
                )
            elif resp.ok:
                data = resp.json()
                display_id = data.get("orderId", order_id)
                status = data.get("status", "Processing")
                dispatcher.utter_message(
                    text=f"Your order {display_id} is currently in '{status}' status."
                )
            else:
                print(f"----- ORDER API ERROR -----: {resp.status_code} {resp.text}", flush=True)
                dispatcher.utter_message(
                    text="An error occurred while checking your order status."
                )

        except Exception as e:
            print(f"----- ORDER API ERROR -----: {type(e).__name__}: {e}", flush=True)
            dispatcher.utter_message(
                text="An error occurred while connecting to the store service."
            )

        return [SlotSet("order_id", None)]


class ActionGetProductInfo(Action):
    def name(self) -> Text:
        return "action_get_product_info"

    def run(
        self,
        dispatcher: CollectingDispatcher,
        tracker: Tracker,
        domain: Dict[Text, Any],
    ) -> List[Dict[Text, Any]]:
        product_name = tracker.get_slot("product_name")

        if not product_name or not str(product_name).strip():
            user_text = tracker.latest_message.get("text") or ""
            product_name = extract_product_name(user_text)

        if not product_name or not str(product_name).strip():
            dispatcher.utter_message(
                text="Please provide the name of the product you would like to know about."
            )
            return [SlotSet("product_name", None)]

        lookup_product_and_reply(dispatcher, str(product_name).strip())
        return [SlotSet("product_name", None)]


class ActionFilterProductsByPrice(Action):
    def name(self) -> Text:
        return "action_filter_products_by_price"

    def run(
        self,
        dispatcher: CollectingDispatcher,
        tracker: Tracker,
        domain: Dict[Text, Any],
    ) -> List[Dict[Text, Any]]:
        original_text = (tracker.latest_message.get("text") or "").strip()
        user_text = original_text.lower()

        has_greater = bool(
            re.search(r"\b(?:more\s+than|above|over|greater|higher)\b|වැඩි|>", user_text)
        )
        has_lte_op = bool(re.search(r"<=", user_text))
        has_less = bool(
            re.search(
                r"\b(?:less\s+than|below|under|cheaper|lower)\b|අඩු|<(?!=)",
                user_text,
            )
        )
        has_lte_cue = bool(
            re.search(
                r"\b(?:up\s*to|upto|within|budget|max|maximum|not\s+more\s+than|no\s+more\s+than|at\s+or\s+below|lkr|rupees?|items?|products?)\b"
                r"|\brs\.?(?=\s|\d|$)|රු|ඇතුළත",
                user_text,
            )
        )
        is_standalone_amount = bool(
            re.fullmatch(r"(?:rs\.?|lkr|රු\.?)?\s*\d[\d,]*(?:\.\d+)?", user_text)
        )

        # Bare product names with digits (e.g. "Essentials 3-Stripes Single Jersey Tee")
        if not (has_greater or has_lte_op or has_less or has_lte_cue or is_standalone_amount):
            fallback_name = extract_product_name(original_text) or original_text
            if fallback_name:
                lookup_product_and_reply(dispatcher, fallback_name)
                return [SlotSet("price_amount", None), SlotSet("product_name", None)]

        raw_price = tracker.get_slot("price_amount")
        if not raw_price:
            match = re.search(r"\d[\d,]*(?:\.\d+)?", user_text)
            raw_price = match.group(0) if match else None

        if not raw_price:
            dispatcher.utter_message(
                text="Please specify the price range you are looking for (e.g., items more than 20000)."
            )
            return [SlotSet("price_amount", None)]

        numeric_str = re.sub(r"[^\d.]", "", str(raw_price))
        try:
            amount = float(numeric_str)
        except ValueError:
            dispatcher.utter_message(text="Please provide a valid price value.")
            return [SlotSet("price_amount", None)]

        if has_greater:
            op_key = "gt"
            label = "above"
        elif has_lte_op:
            op_key = "lte"
            label = "at or below"
        elif has_less:
            op_key = "lt"
            label = "under"
        else:
            op_key = "lte"
            label = "at or below"

        try:
            resp = call_backend(
                "/api/chat/bot/products/filter",
                params={"op": op_key, "amount": amount, "limit": 10},
            )

            if resp.ok:
                products = resp.json().get("products", [])
                amount_display = format_price(amount)

                if products:
                    lines = [
                        f"• {p.get('name', 'Unnamed')} — Rs. {format_price(p.get('price'))}"
                        for p in products
                    ]
                    reply = (
                        f"Products {label} Rs. {amount_display} (up to 10):\n"
                        + "\n".join(lines)
                    )
                    dispatcher.utter_message(text=reply)
                else:
                    dispatcher.utter_message(
                        text=f"Sorry, there are currently no products {label} Rs. {amount_display} in our store."
                    )
            else:
                print(f"----- PRICE FILTER API ERROR -----: {resp.status_code} {resp.text}", flush=True)
                dispatcher.utter_message(
                    text="An error occurred while filtering products."
                )

        except Exception as e:
            print(f"----- PRICE FILTER API ERROR -----: {type(e).__name__}: {e}", flush=True)
            dispatcher.utter_message(
                text="An error occurred while connecting to the store service."
            )

        return [SlotSet("price_amount", None)]