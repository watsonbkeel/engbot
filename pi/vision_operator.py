"""Pure operator request contract shared by the Pi owner and public relay."""


def valid_operator_request(body):
    fields=('takeover','idle_takeover','release','renew')
    return (isinstance(body,dict) and not set(body)-set(fields)
            and all(type(body.get(key,False)) is bool for key in fields)
            and sum(body.get(key,False) for key in fields)<=1)
