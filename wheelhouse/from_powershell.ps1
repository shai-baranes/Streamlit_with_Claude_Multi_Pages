$python = '.\.venv\Scripts\python.exe'
$wheel = '.\wheelhouse\streamlit_aggrid-1.2.1.post2-py3-none-any.whl'
$expected = 'a812274e69bc6dcdebdd390c2eca7d0502e90420b869d4abf9d74ca3af47bc51'

if ((Get-FileHash -LiteralPath $wheel -Algorithm SHA256 -ErrorAction Stop).Hash -ne $expected) {
    throw 'Wheel checksum mismatch. Copy a fresh wheel before continuing.'
}

& $python -m pip install --no-index --no-deps --force-reinstall $wheel
if ($LASTEXITCODE -ne 0) { throw 'AgGrid reinstall failed.' }

& $python .\diagnose_aggrid.py --local-only