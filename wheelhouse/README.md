# wheelhouse

사내에서 인터넷과 패키지 저장소 없이 설치하기 위한 wheel 파일이다([D-017](../docs/DECISIONS.md)). 사내로 파일을 옮길 방법이 git뿐이라 저장소에 함께 둔다.

- 대상은 **Python 3.10, Windows 64비트**다. `jiter`, `pydantic_core`, `ruff`는 이 환경 전용 파일이라 다른 Python 버전이나 운영체제에서는 설치되지 않는다. 그런 곳에서는 이 폴더를 쓰지 않고 평소대로 설치한다.
- 버전은 `constraints.txt`와 같다. `setuptools`와 `wheel`은 `pip install -e .`가 빌드할 때 쓴다.
- 파일은 PyPI에서 받은 그대로이며 고치지 않았다. 각 패키지의 라이선스 파일은 wheel 안에 들어 있다.

## 설치

```bash
.venv/Scripts/python -m pip install --no-index --find-links wheelhouse -e ".[dev]" -c constraints.txt
```

pip 설정에 적힌 다른 주소 때문에 멈추거나 실패하면 `--isolated`를 더한다. 이 옵션은 pip의 설정 파일과 환경변수를 읽지 않게 한다.

```bash
.venv/Scripts/python -m pip install --isolated --no-index --find-links wheelhouse -e ".[dev]" -c constraints.txt
```

## 다시 만들기

`constraints.txt`의 버전을 바꾸면 사외에서 이 폴더의 `.whl`을 지우고 다시 받는다. 받은 뒤 파일 수와 버전이 `constraints.txt`와 맞는지 확인한다.

```bash
rm wheelhouse/*.whl
python -m pip download "pydantic>=2.7,<3" "openai>=3.49,<4" "pytest>=8" "ruff>=0.6" "setuptools>=68" wheel exceptiongroup tomli -c constraints.txt --python-version 3.10 --implementation cp --abi cp310 --platform win_amd64 --only-binary=:all: -d wheelhouse
```
