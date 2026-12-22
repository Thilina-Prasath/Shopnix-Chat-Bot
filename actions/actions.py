import os
import re
import time
from pathlib import Path
from typing import Any, Dict, List, Text

import requests
from dotenv import load_dotenv
from rasa_sdk import Action, Tracker
from rasa_sdk.events import SlotSet
from rasa_sdk.executor import CollectingDispatcher

# Load the shopnix-bot/.env file
load_dotenv(Path(__file__).resolve().parent.parent / ".env")

BACKEND_API_URL = os.getenv("BACKEND_API_URL", "http://127.0.0.1:3000").rstrip("/")
BOT_API_KEY = os.getenv("BOT_API_KEY", "")

_session = requests.Session()


def call_backend(
    path: str,
    params: Dict[str, Any] = None,
    max_retries: int = 2,
) -> requests.Response:
    if not BOT_API_KEY:
        raise ValueError("BOT_API_KEY is missing in shopnix-bot/.env")

    url = f"{BACKEND_API_URL}{path}"
    headers = {"x-bot-api-key": BOT_API_KEY}
    last_error = None

    for attempt in range(max_retries):
        try:
            response = _session.get(
                url,
                params=params,
                headers=headers,
                timeout=(10, 25),
            )
            if response.status_code in (502, 503, 504) and attempt < max_retries - 1:
                time.sleep(0.6)
                continue
            return response
        except requests.RequestException as err:
            last_error = err
            print(
                f"Backend HTTP error (attempt {attempt + 1}/{max_retries}) "
                f"for {path}: {type(err).__name__}: {err}"
            )
            if attempt < max_retries - 1:
                time.sleep(0.6)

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
                print(f"----- ORDER API ERROR -----: {resp.status_code} {resp.text}")
                dispatcher.utter_message(
                    text="An error occurred while checking your order status."
                )

        except Exception as e:
            print(f"----- ORDER API ERROR -----: {type(e).__name__}: {e}")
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
            dispatcher.utter_message(
                text="Please provide the name of the product you would like to know about."
            )
            return [SlotSet("product_name", None)]

        product_name = str(product_name).strip()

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
                print(f"----- PRODUCT API ERROR -----: {resp.status_code} {resp.text}")
                dispatcher.utter_message(
                    text="An error occurred while fetching product details."
                )

        except Exception as e:
            print(f"----- PRODUCT API ERROR -----: {type(e).__name__}: {e}")
            dispatcher.utter_message(
                text="An error occurred while connecting to the store service."
            )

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
        raw_price = tracker.get_slot("price_amount")
        user_text = (tracker.latest_message.get("text") or "").lower()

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

        greater_keywords = ["more than", "above", "over", "greater", "higher", "වැඩි", ">"]
        less_keywords = ["less than", "below", "under", "cheaper", "lower", "අඩු", "<"]

        if any(k in user_text for k in greater_keywords):
            op_key = "gt"
            label = "above"
        elif any(k in user_text for k in less_keywords):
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
                print(f"----- PRICE FILTER API ERROR -----: {resp.status_code} {resp.text}")
                dispatcher.utter_message(
                    text="An error occurred while filtering products."
                )

        except Exception as e:
            print(f"----- PRICE FILTER API ERROR -----: {type(e).__name__}: {e}")
            dispatcher.utter_message(
                text="An error occurred while connecting to the store service."
            )

        return [SlotSet("price_amount", None)]