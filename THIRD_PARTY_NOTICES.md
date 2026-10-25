# Third-party notices

The engine embeds data compiled from the open-source projects below. Their
licenses require the notices here to travel with the data.

## IANA Time Zone Database

Zone rules in `core/data/tzdb.bin` are compiled from the IANA Time Zone
Database (tzdata), which is in the public domain. Source: https://www.iana.org/time-zones.
`tools/tzdata.lock` pins the release and the SHA-256 of the source archives.

## holidays (MIT)

National holiday dates in `core/data/calendars/holidays/` are exported by
`tools/export_calendars.py` from the `holidays` Python library (version in
`core/data/calendars/META.json`). Source: https://github.com/vacanza/holidays

Copyright (c) Vacanza Team and individual contributors (see CONTRIBUTORS file)
Copyright (c) dr-prodigy <dr.prodigy.github@gmail.com>, 2017-2023
Copyright (c) ryanss <ryanssdev@icloud.com>, 2014-2017

All rights reserved.

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in
all copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN
THE SOFTWARE.

## exchange_calendars (Apache-2.0)

Exchange closures, early closes and session times in
`core/data/calendars/exchanges/` are exported from the `exchange_calendars`
Python library (version in `core/data/calendars/META.json`).
Source: https://github.com/gerrymanoim/exchange_calendars

Copyright 2018 Quantopian, Inc., and contributors.

Licensed under the Apache License, Version 2.0 (the "License"); you may not use
this data except in compliance with the License. You may obtain a copy of the
License at http://www.apache.org/licenses/LICENSE-2.0. Unless required by
applicable law or agreed to in writing, software distributed under the License
is distributed on an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY
KIND, either express or implied. The data was transformed into a different JSON
format by `tools/export_calendars.py`.

## Build-time only

`pandas` (BSD-3-Clause) is used by the export script and its output is not
redistributed. Official exchange schedules (NYSE, Nasdaq) are used only to
verify the data, in `tests/oracle/official_schedules.py`; none of their text is
shipped.
