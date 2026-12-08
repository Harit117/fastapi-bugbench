from decimal import Decimal

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, status
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from ..cache import get_redis, product_key
from ..db import SessionLocal, get_db
from ..deps import get_current_user
from ..models import AuditLog, Order, OrderItem, Product, User
from ..schemas import OrderCreate, OrderOut

router = APIRouter(prefix="/orders", tags=["orders"])


async def write_audit(event: str, detail: str) -> None:
    async with SessionLocal() as session:
        session.add(AuditLog(event=event, detail=detail))
        await session.commit()


async def _load_order(db: AsyncSession, order_id: int) -> Order | None:
    return (
        await db.execute(
            select(Order).options(selectinload(Order.items)).where(Order.id == order_id)
        )
    ).scalar_one_or_none()


@router.post("", response_model=OrderOut, status_code=status.HTTP_201_CREATED)
async def place_order(
    body: OrderCreate,
    background_tasks: BackgroundTasks,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    order = Order(user_id=user.id, status="placed", total=Decimal("0"), items=[])
    db.add(order)
    total = Decimal("0")
    for item in body.items:
        # Reserve stock atomically: only succeeds if enough stock is left.
        price = (
            await db.execute(
                update(Product)
                .where(Product.id == item.product_id, Product.stock >= item.quantity)
                .values(stock=Product.stock - item.quantity)
                .returning(Product.price)
            )
        ).scalar_one_or_none()
        if price is None:
            await db.rollback()
            if await db.get(Product, item.product_id) is None:
                raise HTTPException(status.HTTP_404_NOT_FOUND, f"Product {item.product_id} not found")
            raise HTTPException(status.HTTP_409_CONFLICT, f"Insufficient stock for product {item.product_id}")
        order.items.append(
            OrderItem(product_id=item.product_id, quantity=item.quantity, unit_price=price)
        )
        total += price * item.quantity
    order.total = total
    await db.commit()

    r = get_redis()
    for item in body.items:
        await r.delete(product_key(item.product_id))
    background_tasks.add_task(write_audit, "order_placed", f"order={order.id} user={user.id}")
    return await _load_order(db, order.id)


@router.get("", response_model=list[OrderOut])
async def list_orders(db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    rows = (
        await db.execute(
            select(Order)
            .options(selectinload(Order.items))
            .where(Order.user_id == user.id)
            .order_by(Order.id.desc())
        )
    ).scalars().all()
    return rows


@router.get("/{order_id}", response_model=OrderOut)
async def get_order(
    order_id: int, db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)
):
    order = await _load_order(db, order_id)
    if order is None or order.user_id != user.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Order not found")
    return order


@router.post("/{order_id}/cancel", response_model=OrderOut)
async def cancel_order(
    order_id: int,
    background_tasks: BackgroundTasks,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    order = await _load_order(db, order_id)
    if order is None or order.user_id != user.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Order not found")
    if order.status != "placed":
        raise HTTPException(status.HTTP_409_CONFLICT, "Order cannot be cancelled")
    order.status = "cancelled"
    for item in order.items:
        await db.execute(
            update(Product)
            .where(Product.id == item.product_id)
            .values(stock=Product.stock + item.quantity)
        )
    await db.commit()

    r = get_redis()
    for item in order.items:
        await r.delete(product_key(item.product_id))
    background_tasks.add_task(write_audit, "order_cancelled", f"order={order.id} user={user.id}")
    return await _load_order(db, order.id)
