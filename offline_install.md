# Python Offline Installation
<i>Python Offline Installation

- ldd --version on Linux
  - pip download --platform manylinux_2_28_x86_64  --platform manylinux_2_17_x86_64  --platform manylinux2014_x86_64 -r ./requirements.txt --python-version 3.11 --no-deps -d ./Gradio/ES_Cluster_Cerebro
  - pip install --no-index --find-links=./offline_packages -r requirements.txt
  - pip download --platform manylinux_2_28_x86_64  --platform manylinux_2_17_x86_64  --platform manylinux2014_x86_64 --no-deps pillow==11.1.0 --python-version 3.9 -d ./Gradio/ES_Cluster_Cerebro/offline_packages
  - pip install ./pillow....whl --no-deps