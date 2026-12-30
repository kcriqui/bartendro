@echo off

SET /P _addr= Enter the dispenser hex address:
SET _chip=m168

avrdude -c usbtiny -p %_chip% -U flash:w:dispenser.hex -B 4
if %ERRORLEVEL% == 0 goto :step2

SET _chip=m168p
avrdude -c usbtiny -p %_chip% -U flash:w:dispenser.hex -B 4
if %ERRORLEVEL% == 0 goto :step2
goto :errors

:step2
avrdude -c usbtiny -p %_chip% -U lfuse:w:0xe2:m -U hfuse:w:0xd7:m -U efuse:w:0xf9:m -B 4
if %ERRORLEVEL% == 0 goto :step3
goto :errors

:step3
avrdude -c usbtiny -p %_chip% -U eeprom:w:0x%_addr%:m
if %ERRORLEVEL% == 0 goto :step4
goto :errors

:step4
echo Successfully programmed %_chip% with address %_addr%
goto :done

:errors
echo .
echo .
echo Errors encountered during execution.  Exited with status: %errorlevel%
echo .
echo .

:done
