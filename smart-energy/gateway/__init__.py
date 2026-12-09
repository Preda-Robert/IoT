"""Edge gateway (the Raspberry Pi in the house), between the plugs and the cloud.

The plugs publish Tasmota messages to the local broker. The gateway checks them,
turns the 10 s readings into one summary per minute and republishes them under
upstream/..., which the local broker bridges to the cloud. Commands from the
cloud arrive under downstream/... and are checked before they reach a plug.
"""
