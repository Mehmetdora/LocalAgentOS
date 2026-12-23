from pathlib import Path
import os
import yaml
from pydantic import BaseModel, Field, field_validator
from .store import ROOT, ROLES
from .policy import OrchestrationPolicy, OllamaPolicy

MODELS = ROOT / 'config/models.yaml'
ENV = ROOT / 'config/environment.yaml'


def load():
    model = yaml.safe_load(MODELS.read_text())
    env = yaml.safe_load(ENV.read_text())
    return {'roles': model['roles'], 'candidates': model.get('candidates', {}), 'ollama': model['ollama'],
            'execution': env['execution'], 'research': env['research'], 'paths': env['paths']}


class SettingsUpdate(BaseModel):
    roles: dict[str, str]
    num_ctx: int = Field(ge=1024, le=131072)
    request_timeout_seconds: int = Field(ge=30, le=3600)
    max_attempts: int = Field(ge=1, le=8)
    max_run_hours: float = Field(ge=.1, le=48)
    max_steps: int = Field(ge=2, le=150)
    num_predict: int = Field(ge=128, le=32768)

    @field_validator('roles')
    @classmethod
    def valid_roles(cls, v):
        if set(v) != set(ROLES) or any(not name.strip() or len(name) > 160 for name in v.values()):
            raise ValueError('Beş rol için geçerli model adı gerekli.')
        return v


def validated_section(schema, section):
    fields = {k:v for k,v in section.items() if k in schema.model_fields}
    return schema.model_validate(fields).model_dump()


def enrich(settings):
    """Merge defaults into old persisted snapshots without overriding saved values."""
    settings['execution'] = {**settings['execution'], **validated_section(OrchestrationPolicy, settings['execution'])}
    settings['ollama'] = {**settings['ollama'], **validated_section(OllamaPolicy, settings['ollama'])}
    return settings


def snapshot():
    settings = enrich(load())
    settings['prompts'] = {role:(ROOT/'prompts'/f'{role}.md').read_text() for role in ROLES}
    return settings


def atomic_yaml(path, value):
    temp = path.with_suffix('.tmp')
    temp.write_text(yaml.safe_dump(value, sort_keys=False, allow_unicode=True))
    os.replace(temp, path)


def update(values):
    model = yaml.safe_load(MODELS.read_text())
    env = yaml.safe_load(ENV.read_text())
    model['roles'] = values.roles
    model['ollama'].update(num_ctx=values.num_ctx, request_timeout_seconds=values.request_timeout_seconds, num_predict=values.num_predict)
    env['execution'].update(max_attempts=values.max_attempts, max_run_hours=values.max_run_hours, max_steps=values.max_steps)
    atomic_yaml(MODELS, model)
    atomic_yaml(ENV, env)
    return snapshot()


def update_policy(values: OrchestrationPolicy):
    env = yaml.safe_load(ENV.read_text())
    env['execution'].update(values.model_dump())
    atomic_yaml(ENV, env)
    return snapshot()


def update_ollama(values: OllamaPolicy):
    model = yaml.safe_load(MODELS.read_text())
    model['ollama'].update(values.model_dump())
    atomic_yaml(MODELS, model)
    return snapshot()


def update_roles(roles):
    model = yaml.safe_load(MODELS.read_text())
    model['roles'] = roles
    atomic_yaml(MODELS, model)
    return snapshot()
