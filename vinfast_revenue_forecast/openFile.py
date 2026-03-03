# upgraded_forecast_xgb_lgbm_ensemble.py
import pandas as pd
import numpy as np
import matplotlib.pyplot as plt
import pickle
import warnings
warnings.filterwarnings("ignore")

from sklearn.preprocessing import StandardScaler
from sklearn.metrics import mean_absolute_error, mean_squared_error, r2_score
from sklearn.model_selection import TimeSeriesSplit, GridSearchCV
from xgboost import XGBRegressor

# Try import LightGBM
try:
    from lightgbm import LGBMRegressor
    HAS_LGBM = True
except Exception:
    HAS_LGBM = False
    print("LightGBM not installed / available. Ensemble will use only XGBoost.")

# ====== 0. Parameters you can tune quickly ======
DATA_PATH = "C:\\NDT\\ndt\\Regex\\sale_orders_highlands_multi_line.xlsx"
MODEL_SAVE_PATH = "forecast_ensemble_model.pickle"
FUTURE_DAYS = 30
TS_SPLITS = 5  # number of folds in TimeSeriesSplit (CV)
RANDOM_STATE = 42

# ====== 1. Load and aggregate daily ======
df = pd.read_excel(DATA_PATH)
df['Date'] = pd.to_datetime(df['Date'])
daily_df = df.groupby(df['Date'].dt.date)['Total'].sum().reset_index()
daily_df['ds'] = pd.to_datetime(daily_df['Date'])
daily_df = daily_df.rename(columns={'Total': 'y'})
daily_df = daily_df[['ds', 'y']].sort_values('ds').reset_index(drop=True)

# ====== 2. Feature engineering ======
daily_df['day'] = daily_df['ds'].dt.day
daily_df['month'] = daily_df['ds'].dt.month
daily_df['year'] = daily_df['ds'].dt.year
daily_df['dayofweek'] = daily_df['ds'].dt.dayofweek
daily_df['is_weekend'] = daily_df['dayofweek'].isin([5,6]).astype(int)  # Sat=5 Sun=6

# Add trend
daily_df['trend'] = np.arange(len(daily_df))

# Example holiday list - add real dates (YYYY-MM-DD) or compute programmatically
# Replace / extend this list with your promotions / event dates for best results
holiday_list = [
    "2024-01-01", "2024-02-10", "2024-02-11", "2024-02-12",  # example Tết etc.
    "2024-04-30", "2024-05-01", "2024-12-25"
]
holiday_dates = pd.to_datetime(holiday_list, errors='coerce')
daily_df['is_holiday'] = daily_df['ds'].isin(holiday_dates).astype(int)

# Lags
for L in [1, 7, 14, 30]:
    daily_df[f'lag{L}'] = daily_df['y'].shift(L)

# Rolling means and stds
daily_df['roll7_mean'] = daily_df['y'].rolling(7).mean()
daily_df['roll14_mean'] = daily_df['y'].rolling(14).mean()
daily_df['roll30_mean'] = daily_df['y'].rolling(30).mean()

daily_df['roll7_std'] = daily_df['y'].rolling(7).std()
daily_df['roll14_std'] = daily_df['y'].rolling(14).std()

# Lag growth / pct changes
daily_df['pct_change_1'] = daily_df['y'].pct_change(1)
daily_df['pct_change_7'] = daily_df['y'].pct_change(7)

# Drop NA due to lags/rolling
daily_df = daily_df.dropna().reset_index(drop=True)

# ====== 3. Scale target y (important with huge scale) ======
scaler_y = StandardScaler()
daily_df['y_scaled'] = scaler_y.fit_transform(daily_df[['y']])

# ====== 4. Train/test split by time ======
train_size = 0.8
train_len = int(len(daily_df) * train_size)

train_df = daily_df.iloc[:train_len].copy()
test_df = daily_df.iloc[train_len:].copy()

# Features to use
features = [
    'day', 'month', 'year', 'dayofweek', 'is_weekend', 'is_holiday',
    'trend',
    'lag1', 'lag7', 'lag14', 'lag30',
    'roll7_mean', 'roll14_mean', 'roll30_mean',
    'roll7_std', 'roll14_std',
    'pct_change_1', 'pct_change_7'
]

X_train = train_df[features]
y_train = train_df['y_scaled']

X_test = test_df[features]
y_test = test_df['y_scaled']  # scaled target for metric during tuning if desired

# ====== 5. GridSearchCV with TimeSeriesSplit for XGBoost (light grid) ======
tscv = TimeSeriesSplit(n_splits=TS_SPLITS)

xgb = XGBRegressor(objective='reg:squarederror', random_state=RANDOM_STATE, verbosity=0)

param_grid = {
    'n_estimators': [200, 400],
    'max_depth': [4, 6],
    'learning_rate': [0.03, 0.05],
    'subsample': [0.7, 0.9],
    'colsample_bytree': [0.7, 0.9],
    'reg_alpha': [0, 1],
    'reg_lambda': [1, 2]
}

# We use negative RMSE as scoring to pick smallest RMSE
grid = GridSearchCV(
    estimator=xgb,
    param_grid=param_grid,
    scoring='neg_root_mean_squared_error',
    cv=tscv,
    n_jobs=-1,
    verbose=1
)

print("Start GridSearchCV for XGBoost (this may take some minutes)...")
grid.fit(X_train, y_train)
print("GridSearchCV done.")
print("Best params (XGBoost):", grid.best_params_)
print("Best CV score (negative RMSE):", grid.best_score_)

# Best XGBoost model
best_xgb = grid.best_estimator_

# ====== 6. Train LightGBM (optional) ======
best_lgb = None
if HAS_LGBM:
    lgb = LGBMRegressor(random_state=RANDOM_STATE)
    lgb_param_grid = {
        'n_estimators': [200, 400],
        'learning_rate': [0.03, 0.05],
        'num_leaves': [31, 63],
        'reg_alpha': [0, 0.5],
        'reg_lambda': [0.5, 1.0]
    }
    grid_lgb = GridSearchCV(
        estimator=lgb,
        param_grid=lgb_param_grid,
        scoring='neg_root_mean_squared_error',
        cv=tscv,
        n_jobs=-1,
        verbose=1
    )
    print("Start GridSearchCV for LightGBM...")
    grid_lgb.fit(X_train, y_train)
    print("GridSearchCV LGB done.")
    print("Best params (LGB):", grid_lgb.best_params_)
    best_lgb = grid_lgb.best_estimator_

# ====== 7. Final fit on whole train (with early stopping for XGBoost) ======
# Use eval_set as (train, test) but pass scaled targets
if HAS_LGBM and best_lgb is not None:
    # Fit LGB on all train
    best_lgb.fit(X_train, y_train)

# Fit best_xgb with early stopping using part of training splitted by TimeSeriesSplit last fold
# Prepare an eval set from last 10% of train to allow early stopping
val_size = max(1, int(len(X_train) * 0.1))
X_val = X_train.iloc[-val_size:]
y_val = y_train.iloc[-val_size:]
X_train_small = X_train.iloc[:-val_size]
y_train_small = y_train.iloc[:-val_size]

best_xgb.fit(
    X_train_small, y_train_small,
    eval_set=[(X_val, y_val)],
    verbose=False
)

# ====== 8. Predict on test ======
pred_xgb_scaled = best_xgb.predict(X_test)
preds = []
weights = []

# Inverse transform to original scale for metrics
pred_xgb = scaler_y.inverse_transform(pred_xgb_scaled.reshape(-1,1)).flatten()
preds.append(pred_xgb)
weights.append(0.6)  # favor XGBoost slightly

if HAS_LGBM and best_lgb is not None:
    pred_lgb_scaled = best_lgb.predict(X_test)
    pred_lgb = scaler_y.inverse_transform(pred_lgb_scaled.reshape(-1,1)).flatten()
    preds.append(pred_lgb)
    weights.append(0.4)

# Weighted average ensemble
ensemble_pred = np.zeros_like(preds[0])
w_sum = sum(weights)
for p, w in zip(preds, weights):
    ensemble_pred += (p * w)
ensemble_pred = ensemble_pred / w_sum

# True y in original scale
y_test_true = scaler_y.inverse_transform(y_test.values.reshape(-1,1)).flatten()

# Metrics
mae = mean_absolute_error(y_test_true, ensemble_pred)
rmse = np.sqrt(mean_squared_error(y_test_true, ensemble_pred))
r2 = r2_score(y_test_true, ensemble_pred)

print("\n===== Ensemble evaluation on TEST (original scale) =====")
print(f"MAE  = {mae:.2f}")
print(f"RMSE = {rmse:.2f}")
print(f"R²   = {r2:.4f}")

# ====== 9. Forecast next FUTURE_DAYS with recursive lagging ======
last_known = daily_df.copy().reset_index(drop=True)
scaled_prev = list(last_known['y_scaled'].values)
future_dates = pd.date_range(start=last_known['ds'].max() + pd.Timedelta(days=1), periods=FUTURE_DAYS, freq='D')

future_rows = []
for i, dt in enumerate(future_dates):
    # compute features from scaled_prev (scaled space)
    lag1 = scaled_prev[-1]
    lag7 = scaled_prev[-7] if len(scaled_prev) >= 7 else lag1
    lag14 = scaled_prev[-14] if len(scaled_prev) >= 14 else lag1
    lag30 = scaled_prev[-30] if len(scaled_prev) >= 30 else lag1

    roll7_mean = np.mean(scaled_prev[-7:]) if len(scaled_prev) >= 7 else lag1
    roll14_mean = np.mean(scaled_prev[-14:]) if len(scaled_prev) >= 14 else lag1
    roll30_mean = np.mean(scaled_prev[-30:]) if len(scaled_prev) >= 30 else lag1

    roll7_std = np.std(scaled_prev[-7:]) if len(scaled_prev) >= 7 else 0.0
    roll14_std = np.std(scaled_prev[-14:]) if len(scaled_prev) >= 14 else 0.0

    pct_change_1 = (scaled_prev[-1] - scaled_prev[-2]) / (abs(scaled_prev[-2]) + 1e-9) if len(scaled_prev) >= 2 else 0.0
    pct_change_7 = (scaled_prev[-1] - scaled_prev[-7]) / (abs(scaled_prev[-7]) + 1e-9) if len(scaled_prev) >= 7 else 0.0

    row = {
        'ds': dt,
        'day': dt.day,
        'month': dt.month,
        'year': dt.year,
        'dayofweek': dt.dayofweek,
        'is_weekend': int(dt.dayofweek in [5,6]),
        'is_holiday': int(dt in holiday_dates),
        'trend': len(last_known) + i,
        'lag1': lag1,
        'lag7': lag7,
        'lag14': lag14,
        'lag30': lag30,
        'roll7_mean': roll7_mean,
        'roll14_mean': roll14_mean,
        'roll30_mean': roll30_mean,
        'roll7_std': roll7_std,
        'roll14_std': roll14_std,
        'pct_change_1': pct_change_1,
        'pct_change_7': pct_change_7
    }

    X_new = np.array([[
        row['day'], row['month'], row['year'], row['dayofweek'],
        row['is_weekend'], row['is_holiday'], row['trend'],
        row['lag1'], row['lag7'], row['lag14'], row['lag30'],
        row['roll7_mean'], row['roll14_mean'], row['roll30_mean'],
        row['roll7_std'], row['roll14_std'], row['pct_change_1'], row['pct_change_7']
    ]])

    pred_xgb_scaled_new = best_xgb.predict(X_new)
    pred_parts = []
    weights_future = []
    pred_xgb_new = scaler_y.inverse_transform(pred_xgb_scaled_new.reshape(-1,1)).flatten()
    pred_parts.append(pred_xgb_new)
    weights_future.append(0.6)

    if HAS_LGBM and best_lgb is not None:
        pred_lgb_scaled_new = best_lgb.predict(X_new)
        pred_lgb_new = scaler_y.inverse_transform(pred_lgb_scaled_new.reshape(-1,1)).flatten()
        pred_parts.append(pred_lgb_new)
        weights_future.append(0.4)

    # ensemble weighted
    pred_final = np.zeros_like(pred_parts[0])
    wsum = sum(weights_future)
    for p, w in zip(pred_parts, weights_future):
        pred_final += p * w
    pred_final = pred_final / wsum
    # append scaled prediction for future recursive features (we need scaled value)
    # compute scaled_pred to append to scaled_prev to continue recursion:
    # we can approximate scaled_pred by inverse of scaler: use scaler to transform pred_final back
    scaled_pred_for_recursive = scaler_y.transform(pred_final.reshape(-1,1)).flatten()[0]
    scaled_prev.append(scaled_pred_for_recursive)

    row['forecast'] = float(pred_final[0])
    future_rows.append(row)

future_df = pd.DataFrame(future_rows)

print("\n===== Future Forecast (+{} days) =====".format(FUTURE_DAYS))
print(future_df[['ds', 'forecast']])

# ====== 10. Save models & artifacts ======
artifacts = {
    'xgb_model': best_xgb,
    'lgb_model': best_lgb if HAS_LGBM else None,
    'scaler_y': scaler_y,
    'features': features,
    'holiday_list': holiday_list
}

with open(MODEL_SAVE_PATH, "wb") as f:
    pickle.dump(artifacts, f)

print(f"\nSaved ensemble artifacts to {MODEL_SAVE_PATH}")

# ====== 11. Plots ======
plt.figure(figsize=(14,6))
plt.plot(train_df['ds'], train_df['y'], label='Train')
plt.plot(test_df['ds'], test_df['y'], label='Test (true)')
plt.plot(test_df['ds'], ensemble_pred, linestyle='--', label='Ensemble Forecast (Test)')
plt.plot(future_df['ds'], future_df['forecast'], linestyle=':', marker='o', label=f'Future +{FUTURE_DAYS} days')
plt.title("Forecast comparison (Ensemble)")
plt.xlabel("Date")
plt.ylabel("Total")
plt.legend()
plt.tight_layout()
plt.show()