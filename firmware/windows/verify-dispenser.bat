@echo off

SET _chip=m168	
avrdude -c usbtiny -p %_chip% -U flash:v:dispenser.hex -B 8
if %ERRORLEVEL% == 0 goto :step2

SET _chip=m168p
avrdude -c usbtiny -p %_chip% -U flash:v:dispenser.hex -B 8
if %ERRORLEVEL% == 0 goto :step2
goto :errors

:step2
avrdude -c usbtiny -p %_chip% -U lfuse:v:0xe2:m -U hfuse:v:0xd7:m -U efuse:v:0xf9:m -B 2
if %ERRORLEVEL% == 0 goto :step3
goto :errors

:step3
:avrdude -c usbtiny -p %_chip% -U eeprom:r:m
:if %ERRORLEVEL% == 0 goto :step4
:goto :errors

:step4
echo Successfully verified %_chip%
goto :done

:errors
echo .
echo .
echo Errors encountered during execution.  Exited with status: %errorlevel%
echo .
echo .

:done
