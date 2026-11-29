import os
import httpx
from backend.config import local_token

class Api:
    def __init__(self):
        self.client=httpx.Client(base_url=os.getenv("FLEET_API_URL","http://127.0.0.1:8000"),
            headers={"Authorization":"Bearer "+local_token()},timeout=4,trust_env=False)
    def request(self,method,path,**kwargs):
        response=self.client.request(method,"/api"+path,**kwargs)
        if not response.is_success:
            try:
                message=response.json().get("detail",response.text)
            except ValueError:
                message=response.text
            raise ValueError(f"HTTP {response.status_code} · {message}")
        return response
    def get(self,path,**params):
        return self.request("GET",path,params={k:v for k,v in params.items() if v is not None}).json()
    def post(self,path,body):
        return self.request("POST",path,json=body).json()
