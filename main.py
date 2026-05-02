import base64
import json
import logging
from dataclasses import dataclass
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import httpx
from fastapi import FastAPI, HTTPException
from fastapi.responses import RedirectResponse
from serpapi import GoogleSearch


logger = logging.getLogger(__name__)
CLICK_URL_TEMPLATE = (
    "https://api.travelpayouts.com/v1/flight_searches/{search_id}/clicks/{url_num}.json"
    "?marker=621748"
)
AMA_HOST = "ama.onetwotrip.com"
AMA_BOOK_PATH_PREFIX = "/ru/f/book/"
OTT_AMA_DAY_RANGES = {
    "n": set(range(0, 6)),
    "m": set(range(6, 12)),
    "d": set(range(12, 18)),
    "e": set(range(18, 24)),
}


def decode_base64_to_dict(encoded_string):
    try:
        decoded_bytes = base64.b64decode(encoded_string)
        decoded_string = decoded_bytes.decode("utf-8")
        return json.loads(decoded_string)
    except Exception as e:
        print(f"Error decoding base64 to JSON: {e}")
        return None


@dataclass(frozen=True, slots=True)
class AmaFallbackContext:
    origin: str | None
    destination: str | None
    to_date: str | None
    back_date: str | None
    adults: int
    children: int
    infants: int
    travel_class: str
    baggage: bool
    airlines: tuple[str, ...]
    max_stops: int
    to_hour_range: str | None
    from_hour_range: str | None
    no_night_transfer_to: bool
    no_night_transfer_back: bool


def _sanitize_onetwotrip_query(url: str, host: str | None = None) -> str:
    parsed = urlsplit(url)
    if parsed.scheme not in {"http", "https"}:
        return url
    query_items = [
        (key, value)
        for key, value in parse_qsl(parsed.query, keep_blank_values=True)
        if not (key == "meta" and value == "1")
    ]
    return urlunsplit(
        (
            parsed.scheme,
            host or parsed.netloc,
            parsed.path,
            urlencode(query_items, doseq=True),
            parsed.fragment,
        )
    )


def _build_ama_book_fallback_url(redirect_url: str) -> str | None:
    parsed = urlsplit(redirect_url)
    if parsed.scheme not in {"http", "https"}:
        return None
    if not parsed.netloc.endswith("onetwotrip.com"):
        return None
    if not parsed.path.startswith(AMA_BOOK_PATH_PREFIX):
        return None
    return _sanitize_onetwotrip_query(redirect_url, host=AMA_HOST)


def _normalize_click_url(value: object) -> str | None:
    if value is None:
        return None

    url = str(value).strip()
    if not url or url.lower() in {"null", "none", "nan"}:
        return None
    parsed = urlsplit(url)
    if parsed.scheme not in {"http", "https"}:
        return None
    return url


def _get_ama_service_class(travel_class: str) -> str:
    if travel_class == "Y":
        return "E"
    if travel_class == "C":
        return "B"
    return travel_class


def _build_ama_search_url(context: AmaFallbackContext) -> str | None:
    if not context.origin or not context.destination or not context.to_date:
        return None

    iata_origin = context.origin.upper()
    iata_destination = context.destination.upper()
    to_arr = context.to_date.split("-")
    service_class = _get_ama_service_class(context.travel_class)
    if context.back_date:
        back_arr = context.back_date.split("-")
        base_url = (
            f"{to_arr[2]}{to_arr[1]}{iata_origin}{iata_destination}"
            f"{back_arr[2]}{back_arr[1]}?sc={service_class}&ac={context.adults}"
        )
    else:
        base_url = (
            f"{to_arr[2]}{to_arr[1]}{iata_origin}{iata_destination}"
            f"?sc={service_class}&ac={context.adults}"
        )

    all_kids = ""
    if context.infants > 0:
        all_kids += "_".join(["1" for _ in range(context.infants)])
    if context.children > 0:
        all_kids += "_" + "_".join(["7" for _ in range(context.children)])
    if all_kids:
        base_url += f"&ca={all_kids.strip('_')}"

    if context.baggage:
        base_url += "&b=1"

    if context.airlines:
        airlines_set = set(context.airlines)
        if "SU" in airlines_set:
            airlines_set.add("FV")
        elif "FV" in airlines_set:
            airlines_set.add("SU")
        base_url += f"&sa={'_'.join(sorted(airlines_set))}"

    if context.max_stops != -1:
        extended_stops = "_".join(str(i) for i in range(0, context.max_stops + 1))
        base_url += f"&tr={extended_stops}"

    used_to_hour_range = False
    if context.to_hour_range and "-" in context.to_hour_range:
        start_hr, end_hr = map(int, context.to_hour_range.split("-"))
        hours_range = set(range(start_hr, end_hr))
        ranges_to_encounter: list[str] = []
        for key, value in OTT_AMA_DAY_RANGES.items():
            if hours_range.intersection(value):
                ranges_to_encounter.append(key)
        if ranges_to_encounter:
            base_url += f"&st={''.join(ranges_to_encounter)}"
            used_to_hour_range = True

    if context.from_hour_range and "-" in context.from_hour_range:
        start_hr, end_hr = map(int, context.from_hour_range.split("-"))
        hours_range = set(range(start_hr, end_hr))
        ranges_to_encounter = []
        for key, value in OTT_AMA_DAY_RANGES.items():
            if hours_range.intersection(value):
                ranges_to_encounter.append(key)
        if ranges_to_encounter:
            if used_to_hour_range:
                base_url += f"_{''.join(ranges_to_encounter)}"
            else:
                base_url += f"&st=_{''.join(ranges_to_encounter)}"

    if context.no_night_transfer_to or context.no_night_transfer_back:
        base_url += "&wnt=1"

    return "https://ama.onetwotrip.com/ru/f/search/" + base_url


app = FastAPI()


@app.get("/")
async def get_link(
    type_search: str,
    search_id: str,
    url_num: int | str,
    origin: str | None = None,
    destination: str | None = None,
    to_date: str | None = None,
    back_date: str | None = None,
    adults: int = 1,
    children: int = 0,
    infants: int = 0,
    travel_class: str = "Y",
    baggage: bool = False,
    handbag: bool = False,
    airlines: str = "",
    max_stops: int = -1,
    to_hour_range: str | None = None,
    from_hour_range: str | None = None,
    no_night_transfer_to: bool = False,
    no_night_transfer_back: bool = False,
    is_complex: bool = False,
):
    if type_search in {"aviasales", "ama"}:
        url = CLICK_URL_TEMPLATE.format(search_id=search_id, url_num=url_num)
        async with httpx.AsyncClient() as client:
            response = await client.get(url)
        if response.status_code != 200:
            raise HTTPException(
                status_code=500,
                detail="Перезапустите поиск для обновления предложений!",
            )
        data = response.json()
        redirect_url = _normalize_click_url(data.get("url"))
        if not redirect_url:
            raise HTTPException(
                status_code=500,
                detail="Перезапустите поиск для обновления предложений! URL не найден.",
            )

        ama_book_fallback = _build_ama_book_fallback_url(redirect_url)
        if ama_book_fallback:
            logger.info(
                "smart_redirect branch=ama_book_fallback search_id=%s url_num=%s",
                search_id,
                url_num,
            )
            return RedirectResponse(url=ama_book_fallback)

        if type_search == "ama":
            logger.info(
                "smart_redirect branch=ama_passthrough search_id=%s url_num=%s",
                search_id,
                url_num,
            )
            return RedirectResponse(url=_sanitize_onetwotrip_query(redirect_url))

        ama_search_fallback = _build_ama_search_url(
            AmaFallbackContext(
                origin=origin,
                destination=destination,
                to_date=to_date,
                back_date=back_date,
                adults=adults,
                children=children,
                infants=infants,
                travel_class=travel_class,
                baggage=baggage,
                airlines=tuple(code for code in airlines.split(",") if code),
                max_stops=max_stops,
                to_hour_range=to_hour_range,
                from_hour_range=from_hour_range,
                no_night_transfer_to=no_night_transfer_to,
                no_night_transfer_back=no_night_transfer_back,
            )
        )
        if ama_search_fallback:
            logger.info(
                "smart_redirect branch=ama_search_fallback search_id=%s url_num=%s is_complex=%s handbag=%s",
                search_id,
                url_num,
                is_complex,
                handbag,
            )
            return RedirectResponse(url=ama_search_fallback)

        logger.info(
            "smart_redirect branch=ott_passthrough search_id=%s url_num=%s",
            search_id,
            url_num,
        )
        return RedirectResponse(url=_sanitize_onetwotrip_query(redirect_url))
    elif type_search == "gflights":
        try:
            search_params = decode_base64_to_dict(
                search_id
            )  # gflights params b64 string
            search_params["booking_token"] = url_num
            search = GoogleSearch(search_params)
            results = search.get_dict()
            with open("results_GFLIGHTS_LINK.json", "w") as f:
                json.dump(results, f)
            redirect_url = results["search_metadata"]["google_flights_url"]
            return RedirectResponse(url=redirect_url)
        except Exception:
            raise HTTPException(
                status_code=500,
                detail="Перезапустите поиск для обновления предложений! URL не найден.",
            )
    raise HTTPException(status_code=400, detail="Unsupported search type.")


# Запускать с Uvicorn на порту 19777
# uvicorn script_name:app --host 0.0.0.0 --port 19777
