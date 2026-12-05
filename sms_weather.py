"""Bounded structured weather retrieval. Only a requested place leaves the gateway."""
import datetime as dt
import math
import re
from urllib.parse import urlencode
from zoneinfo import ZoneInfo
import requests

GEO = 'https://geocoding-api.open-meteo.com/v1/search'
FORECAST = 'https://api.open-meteo.com/v1/forecast'
MAX_BYTES = 150_000
CODES = {0:'clear',1:'mainly clear',2:'partly cloudy',3:'overcast',45:'fog',48:'freezing fog',
         51:'light drizzle',53:'drizzle',55:'heavy drizzle',56:'freezing drizzle',57:'heavy freezing drizzle',
         61:'light rain',63:'rain',65:'heavy rain',66:'freezing rain',67:'heavy freezing rain',
         71:'light snow',73:'snow',75:'heavy snow',77:'snow grains',80:'light showers',81:'showers',
         82:'heavy showers',85:'snow showers',86:'heavy snow showers',95:'thunderstorms',
         96:'thunderstorms with hail',99:'severe thunderstorms with hail'}


class WeatherUnavailable(Exception):
    pass


def weather_place(query):
    weather_intent = re.search(r'\b(?:weather|forecast)\b',query,re.I)
    located_temperature = re.search(r'\b(?:temperature|conditions)\b.{0,15}\b(?:in|for)\s+',query,re.I)
    if not (weather_intent or located_temperature):
        return None
    # A later explicitly named location replaces an earlier one; a bare time
    # choice leaves the place in the resolved query intact.
    place = None
    for part in query.split(' — '):
        if not re.search(r'\b(?:weather|forecast|temperature|conditions)\b', part, re.I):
            continue
        match = re.search(r'\b(?:in|for|at)\s+(.+)', part, re.I)
        if match:
            candidate = re.split(r'[?!;]|\s+(?:on\s+)?\d{4}-\d{2}-\d{2}\b|\s+(?:on\s+)?\b(?:today|tonight|tomorrow|this|next|right now|currently|monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b',match[1],maxsplit=1,flags=re.I)[0]
            candidate = candidate.strip(' .,:')
            if 2 <= len(candidate) <= 100 and not re.search(r'https?://|\d{4}-',candidate):
                place = candidate
    return place


def _get(url, params):
    try:
        with requests.get(url, params=params, timeout=(3,8), stream=True,
                          allow_redirects=False, headers={'User-Agent':'AndrewPrivateSMSWeather/1.0'}) as response:
            response.raise_for_status()
            if response.status_code != 200:
                raise WeatherUnavailable('Weather service redirected')
            content=bytearray()
            for chunk in response.iter_content(16384):
                content.extend(chunk)
                if len(content)>MAX_BYTES:raise WeatherUnavailable('Weather response too large')
        import json
        value=json.loads(content)
        if not isinstance(value,dict) or value.get('error'):raise WeatherUnavailable('Invalid weather data')
        return value
    except (requests.RequestException,ValueError,TypeError) as exc:
        raise WeatherUnavailable('Weather service unavailable') from exc


def _location(place):
    payload=_get(GEO,{'name':place,'count':10,'language':'en','format':'json'})
    results=payload.get('results',[])
    requested_name=place.split(',')[0].strip()
    # If a space-only city/state query has no results, try a comma before its
    # final token. The geocoder itself validates state/country qualifiers.
    if not results and ',' not in place and ' ' in place:
        city,region=place.rsplit(' ',1)
        requested_name=city
        results=_get(GEO,{'name':city+', '+region,'count':10,'language':'en','format':'json'}).get('results',[])
    candidates={}
    for item in results:
        if not isinstance(item,dict):continue
        name=item.get('name','');region=item.get('admin1','');country=item.get('country_code','')
        if not all(isinstance(v,str) for v in (name,region,country)):continue
        # Ignore prefix-only matches such as a similarly named mobile-home park.
        if name.casefold()!=requested_name.casefold() and len(results)>1:
            continue
        try:
            lat,lon=float(item['latitude']),float(item['longitude'])
            if not (-90<=lat<=90 and -180<=lon<=180):continue
            ZoneInfo(item['timezone'])
        except (KeyError,ValueError,TypeError):continue
        candidates.setdefault((name,region,country),item)
    if not candidates:
        return None, 'I could not resolve that weather location. Please give the city and state or country, for example City, State.'
    if len(candidates)>1:
        labels=['%s, %s, %s'%key for key in list(candidates)[:3]]
        return None, 'Which location did you mean? '+ '; '.join(labels)+'. Please include its state or country.'
    return next(iter(candidates.values())),None


def target_date(query, today):
    # Only the newest explicit time choice wins. Unknown spans are clarified,
    # rather than quietly substituting today's weather.
    for part in reversed(query.split(' — ')):
        text=part.lower()
        explicit=re.search(r'\b(\d{4}-\d{2}-\d{2})\b',text)
        if explicit:
            try:return dt.date.fromisoformat(explicit[1])
            except ValueError:raise WeatherUnavailable('Invalid date')
        if re.search(r'\b(?:tonight|morning|afternoon|evening|next week|this week|weekend|next month|yesterday)\b',text):
            raise WeatherUnavailable('Please specify a daily forecast date')
        if re.search(r'\btomorrow\b',text):return today+dt.timedelta(days=1)
        if re.search(r'\b(?:today|now|currently)\b',text):return today
        for offset,name in enumerate(['monday','tuesday','wednesday','thursday','friday','saturday','sunday']):
            if re.search(r'\b'+name+r'\b',text):
                days=(offset-today.weekday())%7
                return today+dt.timedelta(days=days or 7)
    return today


def _number(value):
    if isinstance(value,bool) or not isinstance(value,(int,float)) or not math.isfinite(value):
        raise WeatherUnavailable('Missing numerical weather data')
    return f'{value:.0f}'


def structured_weather(query, *, now=None):
    """Return (answer, evidence hits), or None when this isn't a located weather request."""
    place=weather_place(query)
    if place is None:return None
    location,error=_location(place)
    if error:return error,[]
    zone=ZoneInfo(location['timezone'])
    now=now or dt.datetime.now(dt.timezone.utc)
    local=now.astimezone(zone)
    try:target=target_date(query,local.date())
    except WeatherUnavailable:
        return 'Which calendar date should I use? I can give a daily weather summary; specify a date such as tomorrow or YYYY-MM-DD.',[]
    if not 0<=(target-local.date()).days<16:
        return 'That date is outside the available 16-day forecast. Please choose a date within the next two weeks.',[]
    celsius=bool(re.search(r'\b(?:celsius|centigrade)\b|°\s*C\b',query,re.I))
    params={'latitude':location['latitude'],'longitude':location['longitude'],
            'current':'temperature_2m,apparent_temperature,weather_code,wind_speed_10m',
            'daily':'weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max',
            'temperature_unit':'celsius' if celsius else 'fahrenheit','wind_speed_unit':'mph',
            'timezone':location['timezone'],'forecast_days':16}
    data=_get(FORECAST,params)
    try:
        daily=data['daily']; index=daily['time'].index(target.isoformat())
        high=_number(daily['temperature_2m_max'][index]);low=_number(daily['temperature_2m_min'][index])
        condition=CODES[daily['weather_code'][index]]
        precip=_number(daily['precipitation_probability_max'][index])
        unit='°C' if celsius else '°F'
        if data['daily_units']['temperature_2m_max']!=unit or data['daily_units']['temperature_2m_min']!=unit:
            raise WeatherUnavailable('Weather unit mismatch')
        label=', '.join(dict.fromkeys(v for v in [location['name'],location.get('admin1'),location.get('country_code')] if v))
        date_label=target.strftime('%a %b %-d, %Y')
        answer=f'{label}, {date_label}: {condition}; high {high}{unit}, low {low}{unit}. Precipitation chance: {precip}%.'
        if target==local.date():
            current=data['current'];stamp=dt.datetime.fromisoformat(current['time']).replace(tzinfo=zone)
            if abs((local-stamp).total_seconds())>10800:raise WeatherUnavailable('Stale current weather')
            if data['current_units']['temperature_2m']!=unit or data['current_units']['wind_speed_10m']!='mp/h':
                raise WeatherUnavailable('Weather unit mismatch')
            current_condition=CODES[current['weather_code']]
            answer=(f'{label}: Open-Meteo estimate at {stamp.strftime("%-I:%M %p %Z")}: '
                    f'{_number(current["temperature_2m"])}{unit}, {current_condition}; '
                    f'feels like {_number(current["apparent_temperature"])}{unit}, wind {_number(current["wind_speed_10m"])} mph. '
                    f'Today ({date_label}): high {high}{unit}, low {low}{unit}; precipitation chance {precip}%.')
    except (KeyError,ValueError,IndexError,TypeError) as exc:
        raise WeatherUnavailable('Missing or mismatched weather data') from exc
    url=FORECAST+'?'+urlencode(params)
    return answer,[{'title':'Open-Meteo structured weather forecast','snippet':answer,'url':url}]
