###########################
# 
# This collection of functions is designed to work with NPS' web services tied to the IRMA
# application suite. 
#
##########################

##########################
# 
# UNIT application. Information about individual park units
# 
########################## 

import ssl

import pandas as pd
import requests
import truststore
from requests.adapters import HTTPAdapter

# Park boundaries. 

def unit_geography(park, detail='feature', dataformat='wkt', timeout=15):
    ## Full URL
    url = f"https://irmaservices.nps.gov/Unit/v2/api/{park}/geography"
    headers = {
        "Accept": "application/json"}
    params = {
        'detail': detail,
        'dataformat': dataformat}

    ## Make the GET request
    response = requests.get(url, headers=headers, params=params, timeout=timeout)

    if response.status_code == 200:
        # Parse the json response
        json_data = response.json()
        if not json_data:
            print(f"No geography data returned for park '{park}'.")
            return None
        json_data = json_data[0]
        return json_data['Geography']
    else:
        print(f"Failed to retrieve data. Status code: {response.status_code}")
        print("Response:", response.text)

# Park profile.

def unit_profile(park, timeout=15):
    ## Full URL
    url = f"https://irmaservices.nps.gov/Unit/v2/api/{park}"
    headers = {
        "Accept": "application/json"}

    ## Make the GET request
    response = requests.get(url, headers=headers, timeout=timeout)

    if response.status_code == 200:
        # Parse the json response
        json_data = response.json()
        if not json_data:
            print(f"No profile data returned for park '{park}'.")
            return None
        json_data = json_data[0]
        return json_data
    else:
        print(f"Failed to retrieve data. Status code: {response.status_code}")
        print("Response:", response.text)

# Units list (units.parquet). Built from three public services: the base Unit
# list, the states/counties list, and the park centroid points.

UNIT_SERVICE_URL = "https://irmaservices.nps.gov/Unit/v2/api"

# Base Unit service fields -> units.parquet column names
UNIT_COLUMNS = {
    'UnitCode': 'unitCode',
    'UnitName': 'unitName',
    'FullName': 'unitFullName',
    'UnitDesignationCode': 'unitDesignationCode',
    'UnitDesignationName': 'unitDesignationName',
    'UnitSubTypeCode': 'unitSubTypeCode',
    'UnitSubTypeName': 'unitSubTypeName',
    'UnitLifecycle': 'unitLifecycle',
    'Network': 'network',
    'NetworkName': 'networkName',
    'Region': 'region',
    'RegionName': 'regionName',
    'StateCodes': 'stateCodes'}

# irmaservices.nps.gov doesn't send its intermediate certificate, so requests' own
# (certifi) certificate check fails. This adapter checks certificates against the
# operating system's store instead (as browsers do), which completes the chain.

class _SystemCertsAdapter(HTTPAdapter):
    def init_poolmanager(self, *args, **kwargs):
        kwargs['ssl_context'] = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        return super().init_poolmanager(*args, **kwargs)

def _get_unit_service(path='', timeout=60):
    ## Full URL
    url = f"{UNIT_SERVICE_URL}/{path}"
    headers = {
        "Accept": "application/json"}

    ## Make the GET request; fail loudly so a partial units list is never written
    with requests.Session() as session:
        session.mount("https://", _SystemCertsAdapter())
        response = session.get(url, headers=headers, timeout=timeout)
    response.raise_for_status()
    return response.json()

# All units, with every field from the base Unit service. StateCodes (a list) is joined with ';'.

def unit_list(timeout=60):
    units = pd.DataFrame(_get_unit_service('', timeout=timeout))
    units = units.rename(columns=UNIT_COLUMNS)
    units['stateCodes'] = units['stateCodes'].map(
        lambda codes: ';'.join(codes) if isinstance(codes, list) and codes else None)
    return units

# One record per unit and county, from the states service.

def unit_counties(timeout=60):
    records = []
    for state in _get_unit_service('states', timeout=timeout):
        for county in state.get('Counties') or []:
            for unit_code in county.get('UnitCodes') or []:
                records.append({
                    'unitCode': unit_code,
                    'stateCode': state.get('Code'),
                    'stateFipsCode': state.get('FipsCode'),
                    'stateName': state.get('Name'),
                    'countyId': county.get('Id'),
                    'countyCode': county.get('Fips'),
                    'countyName': county.get('Name')})
    columns = ['unitCode', 'stateCode', 'stateFipsCode', 'stateName', 'countyId', 'countyCode', 'countyName']
    counties = pd.DataFrame(records, columns=columns)
    counties['countyId'] = counties['countyId'].astype('Int64')
    return counties

# Park centroids as WKT points ("POINT (longitude latitude)"); missing where the unit has no point.

def unit_points(timeout=60):
    points = pd.DataFrame(_get_unit_service('unitpoints', timeout=timeout))
    points = points.reindex(columns=['Code', 'Latitude', 'Longitude'])
    has_point = points['Latitude'].notna() & points['Longitude'].notna()
    points['parkCentroid'] = None
    points.loc[has_point, 'parkCentroid'] = [
        f"POINT ({lon} {lat})" for lon, lat in zip(points.loc[has_point, 'Longitude'], points.loc[has_point, 'Latitude'])]
    return points.rename(columns={'Code': 'unitCode'})[['unitCode', 'parkCentroid']]

# The NPS units list: one record per unit and county (one record for units with no
# county), with the base Unit fields, state/county fields, and park centroid.

def units_table(timeout=60):
    units = unit_list(timeout=timeout)
    units = units.merge(unit_counties(timeout=timeout), on='unitCode', how='left')
    units = units.merge(unit_points(timeout=timeout), on='unitCode', how='left')
    return units.sort_values(['unitCode', 'stateCode', 'countyName'], na_position='last').reset_index(drop=True)

