#property strict

input bool BridgeEnabled = false;
input string SignalEndpoint = "http://127.0.0.1:5000/copy-trading/webhook/signal";
input string WebhookToken = "";
input double ObservedWinRate = 0.75;
input int SampleSize = 200;
input int RequestTimeoutMs = 3000;

ulong dealQueue[256];
int queueHead = 0;
int queueTail = 0;
int queueCount = 0;

int OnInit()
{
   EventSetTimer(1);
   return INIT_SUCCEEDED;
}

void OnDeinit(const int reason)
{
   EventKillTimer();
}

void OnTradeTransaction(
   const MqlTradeTransaction &transaction,
   const MqlTradeRequest &request,
   const MqlTradeResult &result
)
{
   if(!BridgeEnabled || transaction.type != TRADE_TRANSACTION_DEAL_ADD || transaction.deal == 0)
      return;

   if(queueCount >= ArraySize(dealQueue))
   {
      Print("CopyTradingSignalBridge queue full; deal left for manual reconciliation: ", transaction.deal);
      return;
   }

   dealQueue[queueTail] = transaction.deal;
   queueTail = (queueTail + 1) % ArraySize(dealQueue);
   queueCount++;
}

void OnTimer()
{
   if(!BridgeEnabled || queueCount == 0)
      return;

   ulong dealTicket = dealQueue[queueHead];
   queueHead = (queueHead + 1) % ArraySize(dealQueue);
   queueCount--;
   SendDealSignal(dealTicket);
}

void SendDealSignal(const ulong dealTicket)
{
   if(StringLen(WebhookToken) < 32)
   {
      Print("CopyTradingSignalBridge disabled: WebhookToken must contain at least 32 characters");
      return;
   }
   if(!HistoryDealSelect(dealTicket))
   {
      Print("CopyTradingSignalBridge could not load deal: ", dealTicket);
      return;
   }

   ENUM_DEAL_ENTRY entry = (ENUM_DEAL_ENTRY)HistoryDealGetInteger(dealTicket, DEAL_ENTRY);
   ENUM_DEAL_TYPE dealType = (ENUM_DEAL_TYPE)HistoryDealGetInteger(dealTicket, DEAL_TYPE);
   if(entry != DEAL_ENTRY_IN || (dealType != DEAL_TYPE_BUY && dealType != DEAL_TYPE_SELL))
      return;

   string symbol = HistoryDealGetString(dealTicket, DEAL_SYMBOL);
   double price = HistoryDealGetDouble(dealTicket, DEAL_PRICE);
   double stopLoss = HistoryDealGetDouble(dealTicket, DEAL_SL);
   double takeProfit = HistoryDealGetDouble(dealTicket, DEAL_TP);
   if(price <= 0 || stopLoss <= 0 || takeProfit <= 0)
   {
      Print("CopyTradingSignalBridge skipped deal without entry, stop and target: ", dealTicket);
      return;
   }

   string side = dealType == DEAL_TYPE_BUY ? "BUY" : "SELL";
   int digits = (int)SymbolInfoInteger(symbol, SYMBOL_DIGITS);
   string body = StringFormat(
      "{\"source_event_id\":\"deal-%I64u\",\"symbol\":\"%s\",\"side\":\"%s\","
      "\"entry_price\":\"%s\",\"stop_loss\":\"%s\",\"take_profit\":\"%s\","
      "\"observed_win_rate\":\"%.6f\",\"sample_size\":%d}",
      dealTicket,
      symbol,
      side,
      DoubleToString(price, digits),
      DoubleToString(stopLoss, digits),
      DoubleToString(takeProfit, digits),
      ObservedWinRate,
      SampleSize
   );

   char requestData[];
   char responseData[];
   string responseHeaders;
   StringToCharArray(body, requestData, 0, WHOLE_ARRAY, CP_UTF8);
   ArrayResize(requestData, ArraySize(requestData) - 1);
   string headers = "Content-Type: application/json\r\nX-Copy-Trading-Token: " + WebhookToken + "\r\n";
   ResetLastError();
   int status = WebRequest(
      "POST",
      SignalEndpoint,
      headers,
      RequestTimeoutMs,
      requestData,
      responseData,
      responseHeaders
   );
   if(status != 200 && status != 201)
      Print("CopyTradingSignalBridge delivery failed; deal=", dealTicket, ", status=", status, ", error=", GetLastError());
}
