import base64
import json

import httpx
from fastapi import FastAPI, HTTPException
from fastapi.responses import RedirectResponse
from serpapi import GoogleSearch


def decode_base64_to_dict(encoded_string):
    try:
        decoded_bytes = base64.b64decode(encoded_string)
        decoded_string = decoded_bytes.decode("utf-8")
        return json.loads(decoded_string)
    except Exception as e:
        print(f"Error decoding base64 to JSON: {e}")
        return None


app = FastAPI()


@app.get("/")
async def get_link(type_search: str, search_id: str, url_num: int | str):
    if type_search == "aviasales":
        url = f"https://api.travelpayouts.com/v1/flight_searches/{search_id}/clicks/{url_num}.json?marker=621748"
        print(url)
        async with httpx.AsyncClient() as client:
            response = await client.get(url)
        if response.status_code != 200:
            raise HTTPException(
                status_code=500,
                detail="Перезапустите поиск для обновления предложений!",
            )
        data = response.json()
        redirect_url = data.get("url")
        if not redirect_url:
            raise HTTPException(
                status_code=500,
                detail="Перезапустите поиск для обновления предложений! URL не найден.",
            )

        if "onetwotrip.com" in redirect_url:
            redirect_url = redirect_url.replace("&meta=1&", "&")
        return RedirectResponse(url=redirect_url)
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


# Запускать с Uvicorn на порту 19777
# uvicorn script_name:app --host 0.0.0.0 --port 19777
