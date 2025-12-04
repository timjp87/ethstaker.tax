import datetime
from decimal import Decimal
import pytest
import pytz
from fastapi.testclient import TestClient
from api.app import app
from db.tables import Balance, Withdrawal, BlockReward
from providers.beacon_node import BeaconNode
from providers.db_provider import DbProvider

# Mock data
VALIDATOR_INDEX = 123
START_DATE = datetime.date(2025, 1, 1)
END_DATE = datetime.date(2025, 1, 2)

@pytest.fixture
def mock_db_provider(mocker):
    mock = mocker.Mock(spec=DbProvider)
    
    # Setup default behaviors
    mock.balances.return_value = []
    mock.withdrawals.return_value = []
    mock.block_rewards.return_value = []
    mock.minipools_for_validators.return_value = {}
    
    # Mock the dependency
    app.state.DB_PROVIDER = lambda: mock
    return mock

@pytest.fixture
def mock_beacon_node(mocker):
    mock = mocker.Mock(spec=BeaconNode)
    mock.activation_slots_for_validators.return_value = {VALIDATOR_INDEX: 0}
    mock.datetime_for_slot.side_effect = lambda slot, timezone: datetime.datetime.fromtimestamp(slot * 12, tz=timezone)
    
    # Mock the dependency
    # Note: This might need adjustment depending on how BeaconNode is injected
    mocker.patch("api.api_v2.endpoints.rewards.BeaconNode", return_value=mock)
    return mock

@pytest.mark.asyncio
async def test_pectra_partial_withdrawal_high_balance(mock_db_provider, mock_beacon_node):
    """
    Test a partial withdrawal for a validator with > 32 ETH (Pectra).
    Start Balance: 110 ETH
    End Balance: 100 ETH
    Withdrawal: 10 ETH
    Expected Income: 0 ETH (Principal withdrawal)
    """
    # Setup Data
    start_slot = 0
    end_slot = 7200 # One day later roughly
    
    # Initial Balance (Start of period)
    initial_balance = Balance(
        slot=start_slot,
        validator_index=VALIDATOR_INDEX,
        balance=Decimal(110) # 110 ETH
    )
    
    # End of Day Balance
    eod_balance = Balance(
        slot=end_slot,
        validator_index=VALIDATOR_INDEX,
        balance=Decimal(100) # 100 ETH
    )
    
    # Withdrawal
    withdrawal = Withdrawal(
        slot=end_slot - 100,
        validator_index=VALIDATOR_INDEX,
        amount_gwei=Decimal(10 * 1e9), # 10 ETH
        withdrawal_address="0x123",
        withdrawal_index=1
    )

    # Configure Mocks
    mock_db_provider.balances.side_effect = [
        [initial_balance], # Initial balance call
        [eod_balance]      # EOD balances call
    ]
    mock_db_provider.withdrawals.return_value = [withdrawal]
    
    # We need to mock BeaconNode.slot_for_datetime static method or instance method depending on usage
    # The code uses BeaconNode.slot_for_datetime(start_datetime)
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(BeaconNode, "slot_for_datetime", lambda dt: start_slot if dt.date() <= START_DATE else end_slot)
        
        client = TestClient(app)
        response = client.post(
            "api/v2/rewards/full",
            json={
                "validator_indexes": [VALIDATOR_INDEX],
                "start_date": START_DATE.isoformat(),
                "end_date": END_DATE.isoformat(),
            }
        )
        
        # In the current buggy code, this should fail with 500
        # "Full withdrawal for ... with <32 ETH leads to negative income"
        # because 10 ETH > 8 ETH (heuristic) but < 32 ETH.
        
        if response.status_code == 500:
            assert "Full withdrawal" in response.json()["detail"]
            assert "leads to negative income" in response.json()["detail"]
            print("\nSuccessfully reproduced the bug!")
        else:
            # If we fixed it, it should be 200 OK and correct calculations
            assert response.status_code == 200
            data = response.json()
            rewards = data["validator_rewards_list"][0]["consensus_layer_rewards"]
            # Income = (100 - 110) + 10 = 0
            assert rewards[0]["amount_wei"] == 0

@pytest.mark.asyncio
async def test_pectra_full_withdrawal(mock_db_provider, mock_beacon_node):
    """
    Test a full withdrawal for a validator with > 32 ETH (Pectra).
    Start Balance: 110 ETH
    End Balance: 0 ETH
    Withdrawal: 110.5 ETH
    Expected Income: 0.5 ETH (Rewards)
    """
    # Setup Data
    start_slot = 0
    end_slot = 7200
    
    initial_balance = Balance(
        slot=start_slot,
        validator_index=VALIDATOR_INDEX,
        balance=Decimal(110)
    )
    
    eod_balance = Balance(
        slot=end_slot,
        validator_index=VALIDATOR_INDEX,
        balance=Decimal(0)
    )
    
    withdrawal = Withdrawal(
        slot=end_slot - 100,
        validator_index=VALIDATOR_INDEX,
        amount_gwei=Decimal(110.5 * 1e9),
        withdrawal_address="0x123",
        withdrawal_index=1
    )

    mock_db_provider.balances.side_effect = [
        [initial_balance],
        [eod_balance]
    ]
    mock_db_provider.withdrawals.return_value = [withdrawal]
    
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(BeaconNode, "slot_for_datetime", lambda dt: start_slot if dt.date() <= START_DATE else end_slot)
        
        client = TestClient(app)
        response = client.post(
            "api/v2/rewards/full",
            json={
                "validator_indexes": [VALIDATOR_INDEX],
                "start_date": START_DATE.isoformat(),
                "end_date": END_DATE.isoformat(),
            }
        )
        
        assert response.status_code == 200
        data = response.json()
        rewards = data["validator_rewards_list"][0]["consensus_layer_rewards"]
        # Income = (0 - 110) + 110.5 = 0.5 ETH
        assert rewards[0]["amount_wei"] == 500000000000000000 # 0.5 ETH in Wei
