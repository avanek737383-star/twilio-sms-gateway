import copy
import datetime as dt
import unittest
from unittest.mock import patch
from sms_weather import structured_weather,weather_place,target_date,WeatherUnavailable,_get

NOW=dt.datetime(2026,11,28,15,0,tzinfo=dt.timezone.utc)
LOCATION={'name':'Allendale','admin1':'Michigan','country_code':'US','latitude':42.97,'longitude':-85.95,'timezone':'America/Detroit'}
DATA={
    'current':{'time':'2026-11-28T10:00','temperature_2m':35.4,'apparent_temperature':28.2,'weather_code':3,'wind_speed_10m':9.1},
    'current_units':{'temperature_2m':'°F','wind_speed_10m':'mp/h'},
    'daily':{'time':['2026-11-28','2026-11-29'],'weather_code':[3,71],'temperature_2m_max':[40.2,36.4],
             'temperature_2m_min':[25.1,23.3],'precipitation_probability_max':[15,65]},
    'daily_units':{'temperature_2m_max':'°F','temperature_2m_min':'°F'}}

class WeatherTests(unittest.TestCase):
    def lookup(self,query,data=None,locations=None):
        with patch('sms_weather._get',side_effect=[{'results':locations or [LOCATION]},data or DATA]) as get:
            result=structured_weather(query,now=NOW)
        return result,get

    def test_current_measurements_units_timestamp_and_source(self):
        (answer,hits),get=self.lookup('Interesting - what might the weather be in Allendale, Michigan?')
        for fact in ['35°F','28°F','9 mph','40°F','25°F','15%','10:00 AM EST','Open-Meteo estimate']:
            self.assertIn(fact,answer)
        self.assertIn('latitude=42.97',hits[0]['url'])
        self.assertEqual(hits[0]['snippet'],answer)
        self.assertEqual(get.call_args_list[0].args[1]['name'],'Allendale, Michigan')

    def test_tomorrow_keeps_place_but_changes_calendar_date(self):
        (answer,_),_=self.lookup("What is the weather in Allendale, Michigan? — Oh - yeah let's do tomorrow")
        for fact in ['Allendale, Michigan','Sun Nov 29, 2026','light snow','36°F','23°F','65%']:
            self.assertIn(fact,answer)
        self.assertNotIn('35°F',answer)
        self.assertNotIn('estimate at',answer)

    def test_new_location_overrides_old_and_newest_time_wins(self):
        self.assertEqual(weather_place('Weather in Allendale, Michigan tomorrow — weather in Paris, France today'),'Paris, France')
        today=dt.date(2026,11,28)
        self.assertEqual(target_date('Weather tomorrow — today instead',today),today)
        self.assertEqual(target_date('Weather in Paris on Sunday',today),dt.date(2026,11,29))
        self.assertIsNone(weather_place('What is weather?'))
        self.assertIsNone(weather_place('At what temperature does pure water boil? Include the pressure assumption and cite a source.'))
        self.assertIsNone(weather_place('What is the melting temperature of copper?'))

    def test_ambiguous_location_requests_clarification_without_forecast(self):
        other=dict(LOCATION,admin1='South Carolina',latitude=33.0)
        with patch('sms_weather._get',return_value={'results':[LOCATION,other]}) as get:
            answer,hits=structured_weather('Weather in Allendale?',now=NOW)
        self.assertIn('Which location',answer);self.assertEqual(hits,[])
        self.assertEqual(get.call_count,1)

    def test_partial_stale_wrong_units_and_out_of_range_dates_never_invent(self):
        for mutate in [lambda d:d['current'].update(time='2026-11-27T10:00'),
                       lambda d:d['daily'].update(temperature_2m_max=[None,None]),
                       lambda d:d['current_units'].update(temperature_2m='°C'),
                       lambda d:d['daily'].update(time=['2026-11-26']),
                       lambda d:d['current'].update(temperature_2m=float('nan'))]:
            data=copy.deepcopy(DATA);mutate(data)
            with self.assertRaises(WeatherUnavailable):self.lookup('Weather in Allendale, Michigan?',data=data)
        with patch('sms_weather._get',return_value={'results':[LOCATION]}) as get:
            answer,hits=structured_weather('Weather in Allendale, Michigan on 2026-12-25',now=NOW)
            self.assertIn('outside',answer);self.assertEqual(hits,[]);self.assertEqual(get.call_count,1)

    def test_celsius_requested_and_checked(self):
        data=copy.deepcopy(DATA)
        data['daily_units']={'temperature_2m_max':'°C','temperature_2m_min':'°C'}
        (answer,_),get=self.lookup('Weather in Allendale, Michigan tomorrow in celsius?',data=data)
        self.assertIn('36°C',answer)
        self.assertEqual(get.call_args.args[1]['temperature_unit'],'celsius')

    def test_fixed_origin_bounded_body_and_no_redirects(self):
        response=unittest.mock.MagicMock(status_code=200)
        response.iter_content.return_value=[b'x'*150001]
        response.__enter__.return_value=response
        with patch('sms_weather.requests.get',return_value=response) as get:
            with self.assertRaises(WeatherUnavailable):_get('https://api.open-meteo.com/v1/forecast',{})
        self.assertFalse(get.call_args.kwargs['allow_redirects'])
        self.assertEqual(get.call_args.kwargs['timeout'],(3,8))
