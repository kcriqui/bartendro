@echo off

:SET /P _addr= Enter the dispenser hex address:
SET _chip=m168

avrdude -c usbtiny -p %_chip% -U eeprom:r:ID.TXT:h -B 4
if %ERRORLEVEL% == 0 goto :step4

SET _chip=m168p
avrdude -c usbtiny -p %_chip% -U eeprom:r:ID.TXT:h -B 4
if %ERRORLEVEL% == 0 goto :step4
goto :errors

:step4
set /P _id=<ID.TXT
set _id1=%_id:~0,4%


echo Dispenser MCU %_chip% has address %_id1%
goto :done

:errors
echo .
echo .
echo Errors encountered during execution.  Exited with status: %errorlevel%
echo .
echo .

:done
