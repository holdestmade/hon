import logging

from homeassistant.helpers.update_coordinator import CoordinatorEntity, UpdateFailed

from .base import HonDeviceInfoMixin, appliance_name
from .command import HonCommand
from .parameter import HonParameterFixed

_LOGGER = logging.getLogger(__name__)

# Parameters whose value reported by the hOn cloud is unreliable: the appliance
# accepts the new value, but the cloud keeps reporting the old/invalid one
# (see gvigroux/hon#268 for echoStatus). Because every command re-sends the full
# parameter set from the last cloud state, the stale value would be sent again
# with the next command. For these keys the value chosen in Home Assistant is
# kept locally and wins over the cloud value.
STICKY_PARAMETERS = ("echoStatus",)

class HonDevice(HonDeviceInfoMixin, CoordinatorEntity):
    def __init__(self, hon, coordinator, appliance) -> None:
        super().__init__(coordinator)

        self._hon           = hon
        self._coordinator   = coordinator
        self._appliance     = appliance
        self._brand         = appliance["brand"]
        self._type_name     = appliance["applianceTypeName"]
        self._type_id       = appliance["applianceTypeId"]
        self._name          = appliance_name(appliance)
        self._mac           = appliance["macAddress"]
        self._model         = appliance["modelName"]
        self._series        = appliance.get("series", "")
        self._model_id      = appliance["applianceModelId"]
        self._serial_number = appliance["serialNumber"]
        self._fw_version    = appliance["fwVersion"]

        self._commands              = {}
        self._appliance_model       = {}
        self._attributes            = {}
        self._statistics            = {}
        self._sticky_parameters     = {}
        # True once the cloud has returned a usable shadow for this appliance.
        self._has_context           = False


    def __getitem__(self, item):
        if "." in item:
            result = self.data
            for key in item.split("."):
                if all([k in "0123456789" for k in key]) and type(result) is list:
                    result = result[int(key)]
                else:
                    result = result[key]
            return result
        else:
            if item in self.data:
                return self.data[item]
            if item in self.attributes["parameters"]:
                return self.attributes["parameters"].get(item)
            return self.appliance[item]

    def set_sticky(self, item, value):
        """Remember a locally chosen value for a parameter the cloud reports unreliably."""
        if item not in STICKY_PARAMETERS or value is None:
            return
        value = str(value)
        self._sticky_parameters[item] = value
        self._attributes.setdefault("parameters", {})[item] = value

    def _remember_sticky(self, parameters):
        for key in STICKY_PARAMETERS:
            if key in parameters:
                self.set_sticky(key, parameters[key])

    def _apply_sticky(self):
        if self._sticky_parameters:
            self._attributes.setdefault("parameters", {}).update(self._sticky_parameters)

    def set(self, item, value):
        if item in STICKY_PARAMETERS:
            self.set_sticky(item, value)
            return
        if item in self.data:
            self.data[item] = value
        elif item in self.attributes["parameters"]:
            self.attributes["parameters"][item] = value
        else: 
            self.appliance[item] = value
    
    def get(self, item, default=None):
        try:
            return self[item]
        except (KeyError, IndexError):
            return default
    
    def getInt(self, item):
        return int(self.get(item,0))

    def getFloat(self, item):
        return float(self.get(item,0))

    def has(self, item):
        return self.get(item) is not None

    @staticmethod
    def _short_program_name(program_name):
        """PROGRAMS.WM.COTTON -> cotton; anything else is returned lowercased."""
        name = program_name.lower()
        parts = name.split(".")
        return parts[2] if len(parts) == 3 else name

    def getProgramName(self):
        """Return the running program, looked up in the three places hOn puts it."""
        try:
            candidates = (
                ("activity.attributes",
                 self._attributes.get("activity", {}).get("attributes", {}).get("programName")),
                ("attributes",
                 self._attributes.get("programName")),
                ("commandHistory",
                 self._attributes.get("commandHistory", {}).get("command", {}).get("programName")),
            )

            for source, program_name in candidates:
                if program_name:
                    _LOGGER.debug(
                        "[%s] Found program name in %s: %s", self._name, source, program_name
                    )
                    return self._short_program_name(program_name)

            _LOGGER.debug("[%s] Program name not found in any location", self._name)

        except (AttributeError, TypeError) as err:
            _LOGGER.debug("[%s] Failed to get program name: %s", self._name, err)

        return None

    async def load_context(self):
        """Refresh the appliance state from the cloud.

        The response is parsed on the side and only replaces the current
        attributes once it is known to be good. A failed refresh (cloud outage,
        expired login, empty payload) used to wipe the attributes, so every
        entity flipped to "None" and back on the next poll, re-firing state
        triggers (gvigroux/hon#383).
        """
        data = await self._hon.async_get_context(self) or {}
        attributes = dict(data)
        shadow = attributes.pop("shadow", None) or {}
        parameters = shadow.get("parameters")

        if parameters:
            attributes["parameters"] = {
                **(attributes.get("parameters") or {}),
                **{name: values.get("parNewVal") for name, values in parameters.items()},
            }
            self._attributes = attributes
            self._has_context = True
            self._apply_sticky()
            return

        if self._has_context:
            # Keep the last good state and let the coordinator mark the entities
            # unavailable until the cloud answers again.
            raise UpdateFailed(f"hOn returned no device context for {self._name}")

        # Never had a usable shadow (e.g. an appliance that does not report one,
        # or the cloud failing at startup): keep whatever the response did carry,
        # such as lastConnEvent, without wiping it on an empty answer.
        if attributes:
            self._attributes = attributes
        _LOGGER.warning("Unable to get device context for %s: no shadow parameters in: %s",
                        self._name, data)
            
    @property
    def data(self):
        return {"attributes": self.attributes, "appliance": self.appliance, "statistics": self.statistics, **self.parameters}

    @property
    def appliance_type(self):
        return self._appliance.get("applianceTypeName")

    @property
    def mac_address(self):
        return self._appliance.get("macAddress")

    @property
    def model_name(self):
        return self._appliance.get("modelName")

    @property
    def name(self):
        return self._name

    @property
    def commands_options(self):
        return self._appliance_model.get("options")

    @property
    def commands(self):
        return self._commands
    
    @property
    def attributes(self):
        return self._attributes

    @property
    def statistics(self):
        return self._statistics

    @property
    def appliance(self):
        return self._appliance

    @property
    def settings(self):
        result = {}
        for name, command in self._commands.items():
            for key, setting in command.settings.items():
                result[f"{name}.{key}"] = setting
        return result

    @property
    def parameters(self):
        result = {}
        for name, command in self._commands.items():
            for key, parameter in command.parameters.items():
                result.setdefault(name, {})[key] = parameter.value
        return result
        
    def update_command(self, command, parameters):
        for key in command.parameters.keys():
            param = command.parameters.get(key)

            if (key not in parameters or isinstance(param, HonParameterFixed)):
                continue

            new_val = parameters.get(key)
            if param.value == new_val:
                continue

            try:
                param.value = new_val

            except Exception as e:
                _LOGGER.warning("Update_command: Invalid %s=%s (%s)", key, new_val, e)

                # Fall back to the parameter's own default
                if hasattr(param, "default"):
                    try:
                        param.value = param.default
                        _LOGGER.warning("Update_command: Use Fallback %s -> default %s", key, param.default)
                    except Exception:
                        pass

    def settings_command(self, parameters = {}):
        if( "settings" not in self._commands ):
            raise ValueError("No command to update settings of the device")
        command = self._commands.get("settings")
        self.update_command(command, self.attributes.get("parameters", {}))
        self._remember_sticky(parameters)
        self.update_command(command, parameters)

        # Update for next command (in case no refresh happens yet)
        for key in command.parameters.keys():
            self.attributes.setdefault("parameters", {})[key] = command.parameters.get(key).value

        return command

    def start_command(self, program = None, parameters = {}):
        if( "startProgram" not in self._commands ):
            raise ValueError("No command to start the device")
        command = self._commands.get("startProgram")
        if program is not None:
            command.set_program(program)
        # Return the new default command
        command = self._commands.get("startProgram")
        self.update_command(command, self.attributes.get("parameters", {}))
        self._remember_sticky(parameters)
        self.update_command(command, parameters)
    
        # Update for next command (in case no refresh happens yet)
        for key in command.parameters.keys():
            self.attributes.setdefault("parameters", {})[key] = command.parameters.get(key).value

        return command

    def get_setting(self, setting_key):
        command_name, parameter_key = setting_key.split(".", 1)
        command = self._commands.get(command_name)
        if command is None:
            return None
        return command.settings.get(parameter_key)

    def has_current_setting(self, setting_key):
        command_name, parameter_key = setting_key.split(".", 1)
        command = self._commands.get(command_name)
        if command is None:
            return False
        return parameter_key in command.parameters

    def stop_command(self, parameters = {}):
        if( "stopProgram" in self._commands ):
            command = self._commands.get("stopProgram")
            self.update_command(command, self.attributes["parameters"])
            self.update_command(command, parameters)
            return command
        raise ValueError("No command to stop the device")

    async def load_commands(self):
        commands = await self._hon.load_commands(self._appliance)

        if not commands:
            # Some appliances (e.g. a Haier TV) legitimately return no command
            # set. That's a normal state, not an error worth alarming about.
            _LOGGER.debug(
                "No command set returned for %s (type %s); skipping command setup.",
                self._name, self._type_name,
            )
            return

        try:
            self._appliance_model = commands.pop("applianceModel")
        except KeyError:
            _LOGGER.error("Unable to load device commands. Please try to restart. Current value: [%s]", commands)
            return

        for item in ["options", "dictionaryId"]:
            commands.pop(item, None)

        for command, attr in commands.items():
            if "parameters" in attr:
                self._commands[command] = HonCommand(command, attr, self._hon, self)
            if "setParameters" in attr and "parameters" in attr[list(attr)[0]]:
                self._commands[command] = HonCommand(command, attr.get("setParameters"), self._hon, self)
            elif "parameters" in attr[list(attr)[0]]:
                multi = {}
                for program, attr2 in attr.items():
                    program = program.split(".")[-1].lower()
                    cmd = HonCommand(command, attr2, self._hon, self, multi=multi, program=program)
                    multi[program] = cmd
                    self._commands[command] = cmd

    async def load_statistics(self):
        self._statistics = await self._hon.load_statistics(self)
