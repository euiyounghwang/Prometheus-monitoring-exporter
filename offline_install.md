# Python Offline Installation
<i>Python Offline Installation

- ldd --version on Linux
  - pip download --platform manylinux2014_x86_64  --only-binary=:all: --no-binary=:none: -r requirements.txt --python-version 3.9 -d ./Gradio/ES_Cluster_Cerebro
  - pip install --no-index --find-links=./offline_packages -r requirements.txt
  - pip download --platform manylinux2014_x86_64  --only-binary=:all: --no-binary=:none: pillow==11.1.0 --python-version 3.9 -d ./Gradio/ES_Cluster_Cerebro/offline_packages
  - pip install ./pillow....whl --no-deps