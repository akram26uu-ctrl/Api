# Trainer for the silent risk model: the API image plus numpy/LightGBM.
# The API itself never imports these (it evaluates the stored trees in pure Python).
ARG API_IMAGE=ordium-api:ec2
FROM ${API_IMAGE}
USER root
RUN apt-get update \
 && apt-get install -y --no-install-recommends libgomp1 \
 && rm -rf /var/lib/apt/lists/* \
 && pip install --no-cache-dir "numpy>=2,<3" "lightgbm>=4.5,<5"
USER ordium
CMD ["python", "-m", "scripts.train_risk_model", "--activate-if-ready"]
