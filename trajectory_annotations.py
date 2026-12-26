"""Trusted server-side flight events. Declare only the original CSV fields you need."""

EVENTS = []


def event(*, columns):
    """Register a function for the full recording. Seconds elapsed is always included."""
    fields = (columns,) if isinstance(columns, str) else tuple(columns)

    def register(function):
        EVENTS.append((function, fields))
        return function

    return register


# # Uncomment to mark the last recorded ON reading on the primary trajectory.
# @event(columns=['Power_4'])
# def power_on(df_full, add_annotation):
#     t_event = df_full[df_full['Power_4'] == 'ON']['Seconds elapsed'].tolist()[0]
#     add_annotation(t_event, 'MMC', 'All Powered-ON ')

# Uncomment to mark the last recorded ON reading on the primary trajectory.
@event(columns=['Power_1'])
def power_on(df_full, add_annotation):
    t_event = df_full[df_full['Power_1'] == 'ON']['Seconds elapsed'].tolist()[0]
    add_annotation(t_event, 'MMC', 'POWER#1-ON ')

# Uncomment to mark the last recorded ON reading on the primary trajectory.
@event(columns=['Power_2'])
def power_on(df_full, add_annotation):
    t_event = df_full[df_full['Power_2'] == 'ON']['Seconds elapsed'].tolist()[0]
    add_annotation(t_event, 'MMC', 'POWER#2-ON ')

# Uncomment to mark the last recorded ON reading on the primary trajectory.
@event(columns=['Power_3'])
def power_on(df_full, add_annotation):
    t_event = df_full[df_full['Power_3'] == 'ON']['Seconds elapsed'].tolist()[0]
    add_annotation(t_event, 'MMC', 'POWER#3-ON ')

# Uncomment to mark the last recorded ON reading on the primary trajectory.
@event(columns=['Power_4'])
def power_on(df_full, add_annotation):
    t_event = df_full[df_full['Power_4'] == 'ON']['Seconds elapsed'].tolist()[0]
    add_annotation(t_event, 'MMC', 'All Powered-ON ')
