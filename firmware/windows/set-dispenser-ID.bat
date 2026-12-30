@echo off

SET /P _addr= Enter the dispenser hex address:
SET _chip=m168

avrdude -c usbtiny -p %_chip% -U eeprom:w:0x%_addr%:m
if %ERRORLEVEL% == 0 goto :step4

SET _chip=m168p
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
