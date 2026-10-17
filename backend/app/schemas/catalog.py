from typing import Optional

from pydantic import BaseModel


class CatalogCreate(BaseModel):
    organizacion_id: str
    nombre: str
    descripcion: Optional[str] = None
    tabla_bigquery: str
    permite_imagenes: bool = False


class CatalogFieldCreate(BaseModel):
    nombre_campo: str
    etiqueta: str
    tipo: str
    obligatorio: bool = False
    orden: int