"""Rotte modulari FastAPI di Verice (estratte da `server.py` per ridurre il debito monolitico)."""
from fastapi import FastAPI
from fastapi.routing import APIRoute

from . import chat, conversazioni, epistemic, grc, lavori, modelli, progetti, sistema
from ._contesto import ContestoApp


def registra_rotte(app: FastAPI, ctx: ContestoApp) -> None:
    """Registra tutti i router applicativi sull'istanza FastAPI condividendo `ContestoApp`.

    Le singole `APIRoute` vengono aggiunte direttamente ad `app` (mantenendo `app.routes` piatto
    anche con FastAPI >= 0.168 dove `include_router` annida `_IncludedRouter`)."""
    for modulo in (sistema, modelli, conversazioni, progetti, lavori, grc, epistemic, chat):
        router = modulo.crea_router(ctx)
        for route in router.routes:
            if isinstance(route, APIRoute):
                app.add_api_route(
                    route.path,
                    route.endpoint,
                    methods=list(route.methods),
                    response_class=route.response_class,
                    name=route.name,
                )
            else:
                app.router.routes.append(route)
