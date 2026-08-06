#property strict

input bool BridgeEnabled = false;
input string SignalEndpoint = "http://127.0.0.1:5000/copy-trading/webhook/signal";
input string WebhookToken = "";
input double ObservedWinRate = 0.75;
input int SampleSize = 200;
input int RequestTimeoutMs = 3000;
input int MaxRetryAttempts = 12;
input int MaxRetryDelaySeconds = 300;

enum DeliveryResult
{
   DELIVERY_OK = 0,
   DELIVERY_RETRY = 1,
   DELIVERY_PERMANENT_FAILURE = 2
};

ulong dealQueue[256];
int retryQueue[256];
int queueHead = 0;
int queueTail = 0;
int queueCount = 0;
bool queueDirty = false;
ulong nextAttemptAtMs = 0;

string QueueFileName()
{
   return StringFormat(
      "OpenAlgoCopyTrading\\queue-%I64d.csv",
      AccountInfoInteger(ACCOUNT_LOGIN)
   );
}

string DeadLetterFileName()
{
   return StringFormat(
      "OpenAlgoCopyTrading\\dead-letter-%I64d.csv",
      AccountInfoInteger(ACCOUNT_LOGIN)
   );
}

void LoadQueue()
{
   queueHead = 0;
   queueTail = 0;
   queueCount = 0;

   string fileName = QueueFileName();
   if(!FileIsExist(fileName, FILE_COMMON))
      return;

   int handle = FileOpen(fileName, FILE_READ | FILE_CSV | FILE_ANSI | FILE_COMMON, ',');
   if(handle == INVALID_HANDLE)
   {
      Print("CopyTradingSignalBridge could not open persisted queue; error=", GetLastError());
      return;
   }

   while(!FileIsEnding(handle) && queueCount < ArraySize(dealQueue))
   {
      string ticketText = FileReadString(handle);
      string retryText = FileReadString(handle);
      long signedTicket = StringToInteger(ticketText);
      int attempts = (int)StringToInteger(retryText);
      if(signedTicket <= 0)
         continue;

      dealQueue[queueTail] = (ulong)signedTicket;
      retryQueue[queueTail] = (int)MathMax(0, attempts);
      queueTail = (queueTail + 1) % ArraySize(dealQueue);
      queueCount++;
   }
   FileClose(handle);
   queueDirty = false;
   Print("CopyTradingSignalBridge restored ", queueCount, " queued deal(s)");
}

bool SaveQueue()
{
   string fileName = QueueFileName();
   string temporaryName = fileName + ".tmp";
   int handle = FileOpen(
      temporaryName,
      FILE_WRITE | FILE_CSV | FILE_ANSI | FILE_COMMON,
      ','
   );
   if(handle == INVALID_HANDLE)
   {
      Print("CopyTradingSignalBridge could not persist queue; error=", GetLastError());
      return false;
   }

   for(int offset = 0; offset < queueCount; offset++)
   {
      int index = (queueHead + offset) % ArraySize(dealQueue);
      FileWrite(
         handle,
         StringFormat("%I64u", dealQueue[index]),
         retryQueue[index]
      );
   }
   FileFlush(handle);
   FileClose(handle);

   ResetLastError();
   if(!FileMove(
      temporaryName,
      FILE_COMMON,
      fileName,
      FILE_COMMON | FILE_REWRITE
   ))
   {
      Print("CopyTradingSignalBridge could not replace persisted queue; error=", GetLastError());
      return false;
   }
   queueDirty = false;
   return true;
}

void WriteDeadLetter(const ulong dealTicket, const int attempts, const string reason)
{
   int handle = FileOpen(
      DeadLetterFileName(),
      FILE_READ | FILE_WRITE | FILE_CSV | FILE_ANSI | FILE_COMMON,
      ','
   );
   if(handle == INVALID_HANDLE)
   {
      Print(
         "CopyTradingSignalBridge could not write dead letter; deal=",
         dealTicket,
         ", error=",
         GetLastError()
      );
      return;
   }
   FileSeek(handle, 0, SEEK_END);
   FileWrite(
      handle,
      TimeToString(TimeLocal(), TIME_DATE | TIME_SECONDS),
      StringFormat("%I64u", dealTicket),
      attempts,
      reason
   );
   FileFlush(handle);
   FileClose(handle);
}

void RemoveQueueHead()
{
   if(queueCount == 0)
      return;
   dealQueue[queueHead] = 0;
   retryQueue[queueHead] = 0;
   queueHead = (queueHead + 1) % ArraySize(dealQueue);
   queueCount--;
   queueDirty = true;
   nextAttemptAtMs = 0;
}

void ScheduleRetry(const ulong dealTicket)
{
   retryQueue[queueHead]++;
   queueDirty = true;
   int attemptLimit = (int)MathMax(1, MaxRetryAttempts);
   if(retryQueue[queueHead] >= attemptLimit)
   {
      WriteDeadLetter(dealTicket, retryQueue[queueHead], "retry_limit_reached");
      Print(
         "CopyTradingSignalBridge moved deal to dead letter after retries: ",
         dealTicket
      );
      RemoveQueueHead();
      SaveQueue();
      return;
   }

   int retryCap = (int)MathMax(1, MaxRetryDelaySeconds);
   int delaySeconds = 1;
   for(int step = 1; step < retryQueue[queueHead] && delaySeconds < retryCap; step++)
      delaySeconds *= 2;
   if(delaySeconds > retryCap)
      delaySeconds = retryCap;
   nextAttemptAtMs = GetTickCount64() + ((ulong)delaySeconds * 1000);
   SaveQueue();
   Print(
      "CopyTradingSignalBridge will retry deal=",
      dealTicket,
      " in ",
      delaySeconds,
      " second(s); attempt=",
      retryQueue[queueHead]
   );
}

int OnInit()
{
   LoadQueue();
   EventSetTimer(1);
   return INIT_SUCCEEDED;
}

void OnDeinit(const int reason)
{
   EventKillTimer();
   if(queueDirty)
      SaveQueue();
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
      WriteDeadLetter(transaction.deal, 0, "memory_queue_full");
      Print("CopyTradingSignalBridge queue full; deal moved to dead letter: ", transaction.deal);
      return;
   }

   dealQueue[queueTail] = transaction.deal;
   retryQueue[queueTail] = 0;
   queueTail = (queueTail + 1) % ArraySize(dealQueue);
   queueCount++;
   queueDirty = true;
}

void OnTimer()
{
   if(!BridgeEnabled || queueCount == 0)
      return;
   if(queueDirty && !SaveQueue())
      return;
   if(nextAttemptAtMs > 0 && GetTickCount64() < nextAttemptAtMs)
      return;

   ulong dealTicket = dealQueue[queueHead];
   DeliveryResult result = SendDealSignal(dealTicket);
   if(result == DELIVERY_OK)
   {
      RemoveQueueHead();
      SaveQueue();
      return;
   }
   if(result == DELIVERY_PERMANENT_FAILURE)
   {
      WriteDeadLetter(dealTicket, retryQueue[queueHead], "server_rejected_payload");
      RemoveQueueHead();
      SaveQueue();
      return;
   }
   ScheduleRetry(dealTicket);
}

DeliveryResult SendDealSignal(const ulong dealTicket)
{
   if(StringLen(WebhookToken) < 32)
   {
      Print("CopyTradingSignalBridge waiting: WebhookToken must contain at least 32 characters");
      return DELIVERY_RETRY;
   }
   if(!HistoryDealSelect(dealTicket))
   {
      Print("CopyTradingSignalBridge could not load deal yet: ", dealTicket);
      return DELIVERY_RETRY;
   }

   ENUM_DEAL_ENTRY entry = (ENUM_DEAL_ENTRY)HistoryDealGetInteger(dealTicket, DEAL_ENTRY);
   ENUM_DEAL_TYPE dealType = (ENUM_DEAL_TYPE)HistoryDealGetInteger(dealTicket, DEAL_TYPE);
   if(entry != DEAL_ENTRY_IN || (dealType != DEAL_TYPE_BUY && dealType != DEAL_TYPE_SELL))
      return DELIVERY_OK;

   string symbol = HistoryDealGetString(dealTicket, DEAL_SYMBOL);
   double price = HistoryDealGetDouble(dealTicket, DEAL_PRICE);
   double stopLoss = HistoryDealGetDouble(dealTicket, DEAL_SL);
   double takeProfit = HistoryDealGetDouble(dealTicket, DEAL_TP);
   if(price <= 0 || stopLoss <= 0 || takeProfit <= 0)
   {
      Print("CopyTradingSignalBridge waiting for entry, stop and target: ", dealTicket);
      return DELIVERY_RETRY;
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
   if(status == 200 || status == 201)
      return DELIVERY_OK;
   if(status == 400 || status == 404 || status == 411 || status == 413 || status == 415)
   {
      Print("CopyTradingSignalBridge payload rejected; deal=", dealTicket, ", status=", status);
      return DELIVERY_PERMANENT_FAILURE;
   }

   Print(
      "CopyTradingSignalBridge delivery failed; deal=",
      dealTicket,
      ", status=",
      status,
      ", error=",
      GetLastError()
   );
   return DELIVERY_RETRY;
}
