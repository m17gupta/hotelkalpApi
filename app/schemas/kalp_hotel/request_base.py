from pydantic import BaseModel, ConfigDict, model_validator

def camel_case(value: str) -> str:
    first,*rest=value.split('_')
    return first+''.join(p[:1].upper()+p[1:] for p in rest)

class HotelRequest(BaseModel):
    model_config=ConfigDict(alias_generator=camel_case,populate_by_name=True)

    @model_validator(mode='before')
    @classmethod
    def reject_conflicting_aliases(cls,data):
        if isinstance(data,dict):
            for name,field in cls.model_fields.items():
                alias=field.alias
                if alias and alias!=name and name in data and alias in data and data[name]!=data[alias]:
                    raise ValueError('Conflicting hotel field aliases.')
        return data
