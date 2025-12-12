app.py

import os
import re
import csv
import io
import json
from datetime import datetime
import tempfile

import geopandas as gpd      # shapefile পড়ার জন্য
import requests              # weather + OSM Overpass API এর জন্য

from flask import (
    Flask,
    render_template,
    request,
    Response,
    redirect,
    url_for,
    session,
    jsonify,
)

app = Flask(__name__)
app.secret_key = "change_this_to_a_random_secret_key"  # session এর জন্য

# সব পয়েন্ট (inside + outside, manual + csv)
points = []

# shapefile থেকে আসা GeoJSON data (global)
shapefile_geojson = None

# খুব সিম্পল user store (মেমরিতে)
# key = phone, value = dict(phone, email, password)
users = {}


# ---------- Helper: India boundary check ----------
def is_inside_india(lat, lon):
    """India bounding box: latitude 6 to 38, longitude 68 to 98"""
    return 6 <= lat <= 38 and 68 <= lon <= 98


# ---------- Helper: validation functions ----------
def is_valid_phone(phone: str) -> bool:
    # ঠিক ১০ digit, শুধু সংখ্যা
    return bool(re.fullmatch(r"\d{10}", phone))


def is_valid_email(email: str) -> bool:
    # @nhsrcextn.org দিয়ে শেষ হতে হবে
    return email.lower().endswith("@nhsrcextn.org")


def is_valid_password(pw: str) -> bool:
    # ঠিক ১০ character, অন্তত ১টা uppercase, ১টা lowercase, ১টা digit
    if len(pw) != 10:
        return False
    if not re.search(r"[A-Z]", pw):
        return False
    if not re.search(r"[a-z]", pw):
        return False
    if not re.search(r"\d", pw):
        return False
    return True


# ===================== AUTH ROUTES =====================

@app.route("/signup", methods=["GET", "POST"])
def signup():
    if request.method == "POST":
        phone = request.form.get("phone", "").strip()
        email = request.form.get("email", "").strip()
        password = request.form.get("password", "")

        error = None

        if not is_valid_phone(phone):
            error = "Phone must be exactly 10 digits."
        elif not is_valid_email(email):
            error = "Email must end with @nhsrcextn.org."
        elif not is_valid_password(password):
            error = "Password must be 10 characters with uppercase, lowercase and a number."
        elif phone in users:
            error = "This phone number is already registered."

        if error:
            return render_template("signup.html", error=error, phone=phone, email=email)
        else:
            users[phone] = {
                "phone": phone,
                "email": email,
                "password": password  # demo purpose: plain text
            }
            # সাইন আপ সফল হলে login এ পাঠাই
            return redirect(url_for("login"))

    return render_template("signup.html", error=None, phone="", email="")


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        phone = request.form.get("phone", "").strip()
        password = request.form.get("password", "")

        user = users.get(phone)
        if not user or user["password"] != password:
            error = "Invalid phone or password."
            return render_template("login.html", error=error, phone=phone)

        # login success
        session["user_phone"] = phone
        return redirect(url_for("index"))

    return render_template("login.html", error=None, phone="")


@app.route("/logout")
def logout():
    session.pop("user_phone", None)
    return redirect(url_for("login"))


# ===================== MAIN DASHBOARD =====================

@app.route("/", methods=["GET", "POST"])
def index():
    global shapefile_geojson

    # auth check
    if "user_phone" not in session:
        return redirect(url_for("login"))

    message = ""
    last_lat = ""
    last_lon = ""

    if request.method == "POST":
        form_type = request.form.get("form_type")

        # ------------------ MANUAL INPUT ------------------
        if form_type == "single":
            lat_str = request.form.get("lat", "").strip()
            lon_str = request.form.get("lon", "").strip()
            last_lat, last_lon = lat_str, lon_str

            if not lat_str or not lon_str:
                message = "Please enter both latitude and longitude."
            else:
                try:
                    lat = float(lat_str)
                    lon = float(lon_str)

                    inside = is_inside_india(lat, lon)

                    points.append({
                        "lat": lat,
                        "lon": lon,
                        "source": "input",
                        "inside": inside,
                        "created_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                    })

                    message = "Inside India" if inside else "Outside India (saved)"

                except Exception:
                    message = "Latitude/Longitude must be numeric"

        # ------------------ CSV UPLOAD ------------------
        elif form_type == "csv":
            file = request.files.get("csv_file")
            if not file or file.filename == "":
                message = "Please select a CSV file."
            else:
                try:
                    decoded = file.read().decode("utf-8")
                    rdr = csv.reader(io.StringIO(decoded))

                    total = 0
                    added = 0
                    outside_count = 0

                    for row in rdr:
                        if len(row) < 2:
                            continue
                        try:
                            lat = float(row[0])
                            lon = float(row[1])
                        except Exception:
                            continue

                        total += 1
                        inside = is_inside_india(lat, lon)

                        points.append({
                            "lat": lat,
                            "lon": lon,
                            "source": "csv",
                            "inside": inside,
                            "created_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                        })
                        added += 1
                        if not inside:
                            outside_count += 1

                    message = f"CSV rows: {total}, added: {added}, outside India: {outside_count}"

                except Exception as e:
                    print("CSV Error:", e)
                    message = "CSV file read error."

        # ------------------ SHAPEFILE UPLOAD (ZIP) ------------------
        elif form_type == "shapefile":
            file = request.files.get("shapefile")
            if not file or file.filename == "":
                message = "Please select a shapefile ZIP."
            else:
                tmp_path = None
                try:
                    # shapefile ZIP টেম্প ফাইলে সেভ করি
                    tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".zip")
                    tmp_path = tmp.name
                    file.save(tmp_path)
                    tmp.close()

                    # GeoPandas দিয়ে shapefile পড়ি
                    gdf = gpd.read_file(tmp_path)

                    # GeoJSON এ convert
                    shapefile_geojson = json.loads(gdf.to_json())
                    message = f"Shapefile loaded successfully. Features: {len(gdf)}"

                except Exception as e:
                    print("Shapefile Error:", e)
                    shapefile_geojson = None
                    message = "Error reading shapefile. Make sure it's a valid ZIP."
                finally:
                    if tmp_path and os.path.exists(tmp_path):
                        os.remove(tmp_path)

    # outside India points
    outside_points = [p for p in points if not p["inside"]]
    points_json = json.dumps(points)
    shapefile_json = json.dumps(shapefile_geojson) if shapefile_geojson is not None else "null"

    # phone number mask
    phone = session.get("user_phone")
    if phone and len(phone) >= 5:
        masked_phone = phone[:5] + "XXXXX"
    else:
        masked_phone = "XXXXX"

    return render_template(
        "index.html",
        message=message,
        last_lat=last_lat,
        last_lon=last_lon,
        points=points,
        outside_points=outside_points,
        points_json=points_json,
        shapefile_json=shapefile_json,
        user_phone=phone,
        masked_phone=masked_phone
    )


# 👉 সব পয়েন্টের (inside + outside) CSV
@app.route("/download_all_csv")
def download_all_csv():
    if "user_phone" not in session:
        return redirect(url_for("login"))

    out = io.StringIO()
    wr = csv.writer(out)
    wr.writerow(["Index", "Latitude", "Longitude", "InsideIndia", "Created", "Source"])

    for i, p in enumerate(points, start=1):
        wr.writerow([
            i,
            p["lat"],
            p["lon"],
            "Yes" if p["inside"] else "No",
            p["created_at"],
            p["source"]
        ])

    return Response(
        out.getvalue(),
        mimetype="text/csv",
        headers={"Content-Disposition": "attachment; filename=all_points_india.csv"}
    )


# 👉 শুধু OUTSIDE India পয়েন্টের CSV
@app.route("/download_wrong_csv")
def download_wrong_csv():
    if "user_phone" not in session:
        return redirect(url_for("login"))

    outside = [p for p in points if not p["inside"]]

    out = io.StringIO()
    wr = csv.writer(out)
    wr.writerow(["Index", "Latitude", "Longitude", "Created", "Source"])

    for i, p in enumerate(outside, start=1):
        wr.writerow([i, p["lat"], p["lon"], p["created_at"], p["source"]])

    return Response(
        out.getvalue(),
        mimetype="text/csv",
        headers={"Content-Disposition": "attachment; filename=outside_india_points.csv"}
    )


# ===================== WEATHER API ROUTE (Open-Meteo, NO KEY) =====================

WEATHER_CODE_MAP = {
    0: "Clear sky",
    1: "Mainly clear",
    2: "Partly cloudy",
    3: "Overcast",
    45: "Fog",
    48: "Fog (rime)",
    51: "Light drizzle",
    53: "Moderate drizzle",
    55: "Dense drizzle",
    61: "Slight rain",
    63: "Moderate rain",
    65: "Heavy rain",
    71: "Slight snowfall",
    73: "Moderate snowfall",
    75: "Heavy snowfall",
    80: "Rain showers",
    81: "Rain showers",
    82: "Heavy rain showers",
    95: "Thunderstorm",
    96: "Thunderstorm (hail)",
    99: "Thunderstorm (heavy hail)",
}


@app.route("/api/weather")
def api_weather():
    lat = request.args.get("lat", type=float)
    lon = request.args.get("lon", type=float)

    if lat is None or lon is None:
        return jsonify({"error": "lat and lon are required"}), 400

    try:
        url = "https://api.open-meteo.com/v1/forecast"
        params = {
            "latitude": lat,
            "longitude": lon,
            "current_weather": "true",
            "timezone": "auto",
        }
        resp = requests.get(url, params=params, timeout=5)
        print("Open-Meteo status:", resp.status_code)

        if resp.status_code != 200:
            return jsonify({
                "error": "Weather API error",
                "status_code": resp.status_code
            }), resp.status_code

        data = resp.json()
        current = data.get("current_weather")
        if not current:
            return jsonify({"error": "No current weather data."}), 500

        temp_c = current.get("temperature")
        wind_speed = current.get("windspeed")
        code = current.get("weathercode")
        desc = WEATHER_CODE_MAP.get(code, f"Weather code {code}")

        result = {
            "name": "",
            "temp_c": temp_c,
            "humidity": None,
            "wind_speed": wind_speed,
            "description": desc,
        }
        return jsonify(result)

    except Exception as e:
        print("Weather API error (exception):", e)
        return jsonify({"error": "Failed to fetch weather."}), 500


# ===================== BUFFER এর মধ্যে POI CSV DOWNLOAD (OpenStreetMap) =====================

@app.route("/download_buffer_pois")
def download_buffer_pois():
    """
    lat, lon, radius_km (1–100) নিয়ে Overpass API থেকে
    road / school / hospital / station / shop / govt office / airport / bus stop /
    playground / river type ডেটা এনে CSV বানিয়ে ডাউনলোড করাবে।
    """
    if "user_phone" not in session:
        return redirect(url_for("login"))

    lat = request.args.get("lat", type=float)
    lon = request.args.get("lon", type=float)
    radius_km = request.args.get("radius_km", type=float)

    if lat is None or lon is None or radius_km is None:
        return "Missing lat / lon / radius_km", 400

    if radius_km <= 0 or radius_km > 100:
        return "radius_km must be between 0 and 100", 400

    radius_m = int(radius_km * 1000)

    # Overpass API query – বিভিন্ন category কে এক সাথে আনছি
    # (node + way, around buffer)
    overpass_query = f"""
    [out:json][timeout:40];
    (
      // Schools, colleges, hospitals, govt offices, etc.
      node(around:{radius_m},{lat},{lon})["amenity"~"school|college|university|kindergarten|hospital|clinic|doctors|pharmacy|townhall|public_building|police|fire_station|courthouse|embassy|library|community_centre"];
      way(around:{radius_m},{lat},{lon})["amenity"~"school|college|university|kindergarten|hospital|clinic|doctors|pharmacy|townhall|public_building|police|fire_station|courthouse|embassy|library|community_centre"];

      // Shops / grocery
      node(around:{radius_m},{lat},{lon})["shop"];
      way(around:{radius_m},{lat},{lon})["shop"];

      // Roads (highway)
      way(around:{radius_m},{lat},{lon})["highway"];

      // Bus stops
      node(around:{radius_m},{lat},{lon})["highway"="bus_stop"];

      // Railway stations
      node(around:{radius_m},{lat},{lon})["railway"~"station|halt|stop"];
      way(around:{radius_m},{lat},{lon})["railway"~"station|halt|stop"];

      // Airport / aerodrome
      node(around:{radius_m},{lat},{lon})["aeroway"~"aerodrome|terminal"];
      way(around:{radius_m},{lat},{lon})["aeroway"~"aerodrome|terminal"];

      // Playground
      node(around:{radius_m},{lat},{lon})["leisure"="playground"];
      way(around:{radius_m},{lat},{lon})["leisure"="playground"];

      // Rivers / water bodies
      way(around:{radius_m},{lat},{lon})["waterway"];
      way(around:{radius_m},{lat},{lon})["natural"="water"];
    );
    out center;
    """

    try:
        resp = requests.get(
            "https://overpass-api.de/api/interpreter",
            params={"data": overpass_query},
            timeout=60
        )
        print("Overpass status:", resp.status_code)

        if resp.status_code != 200:
            return f"Overpass API error: {resp.status_code}", 502

        data = resp.json()
        elements = data.get("elements", [])

        out = io.StringIO()
        wr = csv.writer(out)
        wr.writerow([
            "osm_id",
            "osm_type",
            "category",
            "name",
            "latitude",
            "longitude",
            "raw_tags_json"
        ])

        for el in elements:
            el_type = el.get("type")             # node / way / relation
            osm_id = el.get("id")
            tags = el.get("tags", {}) or {}

            name = tags.get("name", "")

            # lat/lon
            lat_el = el.get("lat")
            lon_el = el.get("lon")
            if lat_el is None or lon_el is None:
                center = el.get("center", {})
                lat_el = center.get("lat")
                lon_el = center.get("lon")

            # category guess
            category = ""
            if "amenity" in tags:
                category = f"amenity:{tags['amenity']}"
            elif "shop" in tags:
                category = f"shop:{tags['shop']}"
            elif "highway" in tags:
                category = f"highway:{tags['highway']}"
            elif "railway" in tags:
                category = f"railway:{tags['railway']}"
            elif "aeroway" in tags:
                category = f"aeroway:{tags['aeroway']}"
            elif "leisure" in tags:
                category = f"leisure:{tags['leisure']}"
            elif "waterway" in tags:
                category = f"waterway:{tags['waterway']}"
            elif "natural" in tags:
                category = f"natural:{tags['natural']}"

            wr.writerow([
                osm_id,
                el_type,
                category,
                name,
                lat_el,
                lon_el,
                json.dumps(tags, ensure_ascii=False)
            ])

        filename = f"buffer_pois_{lat}_{lon}_{radius_km}km.csv"
        return Response(
            out.getvalue(),
            mimetype="text/csv",
            headers={"Content-Disposition": f"attachment; filename={filename}"}
        )

    except Exception as e:
        print("Overpass error:", e)
        return "Failed to fetch POIs from Overpass.", 500


if __name__ == "__main__":
    # pip install flask geopandas requests
    app.run(debug=True)
